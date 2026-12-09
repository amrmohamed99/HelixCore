import type { PluginContext } from 'molstar/lib/mol-plugin/context'

export type FigureOptions = { width: number; height: number; dpi: number; background: 'current' | 'white' | 'transparent' }
export const minFigureEdge = 128
export const maxFigureEdge = 4096
const maxFigurePixels = 12_000_000
export const minFigureDpi = 36
export const maxFigureDpi = 1200

export function figureValidation({ width, height, dpi }: FigureOptions) {
  if (![width, height].every(n => Number.isInteger(n) && n >= minFigureEdge && n <= maxFigureEdge))
    return `Enter a whole number from ${minFigureEdge} to ${maxFigureEdge} for each image dimension.`
  if (width * height > maxFigurePixels) return 'Choose dimensions of 12 megapixels or less.'
  if (!Number.isInteger(dpi) || dpi < minFigureDpi || dpi > maxFigureDpi)
    return `Enter a whole number from ${minFigureDpi} to ${maxFigureDpi} for DPI.`
  return ''
}

export function fittedSize(width: number, height: number, cameraWidth: number, cameraHeight: number) {
  const scale = Math.min(width / cameraWidth, height / cameraHeight)
  return { width: Math.max(1, Math.round(cameraWidth * scale)), height: Math.max(1, Math.round(cameraHeight * scale)) }
}

async function setPngDpi(blob: Blob, dpi: number) {
  const { crc } = await import('./molstarRuntime')
  const bytes = new Uint8Array(await blob.arrayBuffer())
  const view = new DataView(bytes.buffer)
  const signature = [137, 80, 78, 71, 13, 10, 26, 10]
  if (bytes.length < 33 || !signature.every((byte, i) => byte === bytes[i])) throw new Error('The image was not encoded as PNG.')
  const chunk = new Uint8Array(21)
  const fields = new DataView(chunk.buffer)
  const pixelsPerMetre = Math.round(dpi / .0254)
  fields.setUint32(0, 9)
  chunk.set([112,72,89,115], 4) // pHYs
  fields.setUint32(8, pixelsPerMetre)
  fields.setUint32(12, pixelsPerMetre)
  chunk[16] = 1
  fields.setUint32(17, crc(chunk, 4, 13))
  const parts: BlobPart[] = [bytes.subarray(0, 8)]
  for (let from = 8; from + 12 <= bytes.length;) {
    const end = from + view.getUint32(from) + 12
    if (end > bytes.length) break
    const type = String.fromCharCode(...bytes.subarray(from+4,from+8))
    if (type !== 'pHYs') parts.push(bytes.subarray(from,end))
    if (type === 'IHDR') parts.push(chunk)
    if (type === 'IEND' && end === bytes.length) return new Blob(parts, { type: 'image/png' })
    from = end
  }
  throw new Error('The PNG image is incomplete.')
}

export async function captureViewerFigure(plugin: PluginContext, options: FigureOptions, signal: AbortSignal) {
  const message = figureValidation(options)
  if (message) throw new Error(message)
  const canvas = plugin.canvas3d
  const helper = plugin.helpers.viewportScreenshot
  if (!canvas || !helper || canvas.webgl.isContextLost || canvas.boundingSphereVisible.radius <= 0)
    throw new Error('There is no visible scene available to capture.')
  if (canvas.props.illumination.enabled)
    throw new Error('This scene uses experimental illumination. Figure export supports standard viewport rendering only.')
  const { width: cameraWidth, height: cameraHeight } = canvas.camera.viewport
  if (!cameraWidth || !cameraHeight) throw new Error('The viewport is not visible.')
  const fitted = fittedSize(options.width, options.height, cameraWidth, cameraHeight)
  const gpuLimit = Math.floor(Math.min(canvas.webgl.maxRenderbufferSize, canvas.webgl.maxTextureSize) / 2)
  if (Math.max(fitted.width, fitted.height) > gpuLimit)
    throw new Error(`This graphics device allows a rendered edge up to ${gpuLimit} px. Choose a smaller image.`)
  signal.throwIfAborted()
  const { values, cropParams, relativeCrop } = helper
  const sceneColor = '#' + canvas.props.renderer.backgroundColor.toString(16).padStart(6, '0')
  let uri: string
  try {
    helper.behaviors.values.next({ ...values, resolution: { name: 'custom', params: fitted }, format: { name: 'png', params: {} },
      axes: { name: 'off', params: {} }, transparent: options.background !== 'current' })
    helper.behaviors.cropParams.next({ ...cropParams, auto: false })
    helper.resetCrop()
    uri = await helper.getImageDataUri()
  } finally {
    if (!signal.aborted) {
      helper.behaviors.values.next(values)
      helper.behaviors.cropParams.next(cropParams)
      helper.behaviors.relativeCrop.next(relativeCrop)
    }
  }
  signal.throwIfAborted()
  const image = new Image()
  image.src = uri
  await image.decode()
  if (image.naturalWidth !== fitted.width || image.naturalHeight !== fitted.height)
    throw new Error('The renderer did not produce the requested viewport size.')
  const out = document.createElement('canvas')
  out.width = options.width
  out.height = options.height
  const ctx = out.getContext('2d')
  if (!ctx) throw new Error('Could not compose the output image.')
  if (options.background !== 'transparent') {
    ctx.fillStyle = options.background === 'white' ? '#ffffff' : sceneColor
    ctx.fillRect(0, 0, out.width, out.height)
  }
  ctx.drawImage(image, Math.floor((out.width-fitted.width)/2), Math.floor((out.height-fitted.height)/2))
  const blob = await new Promise<Blob>((resolve,reject) => out.toBlob(result => {
    if (result) resolve(result)
    else reject(new Error('Could not encode the viewport PNG.'))
  }, 'image/png'))
  const png = await setPngDpi(blob, options.dpi)
  signal.throwIfAborted()
  return { png, padded: fitted.width !== out.width || fitted.height !== out.height }
}
