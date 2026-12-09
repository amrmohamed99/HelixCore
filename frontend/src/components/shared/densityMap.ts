// Preflight dimensions and payload before handing a local map to Mol*.
export const MAX_MAP_BYTES = 40 * 1024 * 1024
const MAX_VOXELS = 4 * 1024 * 1024

function voxelCount(dimensions: number[]) {
  const count = dimensions.reduce((a, b) => a * b, 1)
  if (dimensions.some(n => !Number.isInteger(n) || n < 2 || n > 512) || count > MAX_VOXELS)
    throw new Error('Map dimensions are invalid or exceed the 4,194,304 voxel limit.')
  return count
}

function validateCell(cell: number[], grid: number[]) {
  if (grid.some(n => !Number.isSafeInteger(n) || n <= 0) || cell.some((n, i) =>
    !Number.isFinite(n) || n <= 0 || (i >= 3 && n >= 180)))
    throw new Error('Map cell or grid sampling is invalid.')
  const [a,b,c] = cell.slice(3).map(angle => Math.cos(angle * Math.PI / 180))
  if (1 + 2*a*b*c - a*a - b*b - c*c <= 1e-7) throw new Error('Map cell is degenerate.')
}

export function inspectLocalMap(name: string, bytes: ArrayBuffer) {
  if (bytes.byteLength > MAX_MAP_BYTES) throw new Error('Maps must be at most 40 MiB.')
  if (/\.(brix|omap)$/i.test(name)) {
    const ascii = new TextDecoder('ascii').decode(bytes.slice(0, 512)).trim()
    const parts = ascii.split(/\s+/)
    // Sigma is optional and never used; statistics are computed from voxels.
    if (!(parts.length === 24 || (parts.length === 26 && parts[24] === 'sigma')) || parts[0] !== ':-)' ||
        ['origin','extent','grid','cell','prod','plus'].some((key,i) => parts[[1,5,9,13,20,22][i]] !== key))
      throw new Error('Not a supported ASCII BRIX header. Binary DSN6 is not supported.')
    const nums = (a: number, b: number) => parts.slice(a,b).map(Number)
    const origin = nums(2,5), dims = nums(6,9), grid = nums(10,13), cell = nums(14,20)
    const scale = Number(parts[21]), offset = Number(parts[23])
    const count = voxelCount(dims)
    validateCell(cell,grid)
    if (origin.some(n => !Number.isInteger(n) || Math.abs(n) > 1e6) || !Number.isFinite(scale) ||
        scale <= 0 || !Number.isInteger(offset) || Math.abs(offset) > 1e6)
      throw new Error('BRIX origin or scale is invalid.')
    const [nx,ny,nz] = dims
    const [bx,by,bz] = dims.map(n => Math.ceil(n/8))
    if (bytes.byteLength !== 512 + bx*by*bz*512) throw new Error('BRIX voxel payload size does not match its header.')
    // Transcode to a temporary in-memory CCP4 grid (XYZ axes, mode 2). Decode every
    // 8³ brick including padding, independent of the parser's edge-brick handling.
    const buffer = new ArrayBuffer(1024 + 4*count)
    const out = new DataView(buffer)
    const raw = new Uint8Array(bytes)
    const putInt = (word: number, v: number) => out.setInt32(4*word,v,true)
    const putFloat = (word: number, v: number) => out.setFloat32(4*word,v,true)
    ;[...dims,2,...origin,...grid].forEach((v,i) => putInt(i,v))
    cell.forEach((v,i) => putFloat(i+10,v))
    ;[1,2,3].forEach((v,i) => putInt(i+16,v))
    putInt(22,1)
    new Uint8Array(buffer,208,6).set([77,65,80,32,68,65])
    for (let z=0;z<nz;z++) for (let y=0;y<ny;y++) for (let x=0;x<nx;x++) {
      const brick = ((z>>3)*by + (y>>3))*bx + (x>>3)
      const value = (raw[512 + brick*512 + (z&7)*64 + (y&7)*8 + (x&7)] - offset)/scale
      putFloat(256 + (z*ny+y)*nx+x,value)
    }
    return { buffer, format: 'BRIX', count }
  }
  if (!/\.(ccp4|mrc|map)$/i.test(name) || bytes.byteLength < 1024 ||
      new TextDecoder().decode(bytes.slice(208,212)) !== 'MAP ')
    throw new Error('Choose a valid CCP4/MRC map or ASCII BRIX map. AutoGrid and binary DSN6 maps are not supported.')
  const view = new DataView(bytes)
  const stamp = view.getUint8(212), stamp2 = view.getUint8(213)
  const little = stamp === 68 && stamp2 === 65 || !(stamp === 17 && stamp2 === 17) && view.getInt32(12,true) <= 16
  const int = (word: number) => view.getInt32(4*word,little)
  const float = (word: number) => view.getFloat32(4*word,little)
  const count = voxelCount([int(0),int(1),int(2)])
  validateCell([10,11,12,13,14,15].map(float),[7,8,9].map(int))
  if ([int(16),int(17),int(18)].sort().join() !== '1,2,3' || [49,50,51].map(float).some(n => !Number.isFinite(n)))
    throw new Error('CCP4 axis order or origin is invalid.')
  const width = [1,2,4][int(3)], extended = int(23)
  if (!width || extended < 0 || bytes.byteLength < 1024 + extended + width*count)
    throw new Error('CCP4 voxel payload is truncated or uses an unsupported mode (expected 0, 1, or 2).')
  return {buffer:bytes,format:'CCP4',count}
}

export function measureDensity(values: ArrayLike<number>) {
  let min = Infinity, max = -Infinity, mean = 0, m2 = 0
  for (let i=0;i<values.length;i++) {
    const value = values[i]
    if (!Number.isFinite(value)) throw new Error('Map contains non-finite voxel values.')
    min = Math.min(min,value)
    max = Math.max(max,value)
    const delta = value - mean
    mean += delta/(i+1)
    m2 += delta*(value-mean)
  }
  const sigma = Math.sqrt(m2/values.length)
  if (!(sigma > 0)) throw new Error('Map has no density variation to contour.')
  const histogram = new Array<number>(12).fill(0)
  for (let i=0;i<values.length;i++)
    histogram[Math.min(11,Math.floor((values[i]-min)/(max-min)*12))]++
  return {min,max,mean,sigma,histogram}
}
