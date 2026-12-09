import { execFile } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
import { constants, createReadStream } from 'node:fs'
import { access, realpath, rename, stat, unlink, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { promisify } from 'node:util'

const run = promisify(execFile)
const maxExecutableBytes = 256 * 1024 * 1024
export const dockingToolSettingsFile = 'project-docking-tools.json'

function localExecutablePath(file: string) {
  if (!path.isAbsolute(file) || (process.platform === 'win32' && !/^[a-z]:[\\/].+\.exe$/i.test(file))) {
    throw new Error('Choose an executable on a local drive.')
  }
}

export async function inspectVinaFile(file: string) {
  localExecutablePath(file)
  const resolved = await realpath(file)
  localExecutablePath(resolved)
  const info = await stat(resolved)
  if (!info.isFile() || info.size < 1 || info.size > maxExecutableBytes) {
    throw new Error('Choose a valid AutoDock Vina executable no larger than 256 MB.')
  }
  await access(resolved, constants.X_OK)
  async function fingerprint() {
    const digest = createHash('sha256')
    for await (const chunk of createReadStream(resolved)) digest.update(chunk)
    return digest.digest('hex')
  }
  const sha256 = await fingerprint()
  let version: string
  try {
    const { stdout, stderr } = await run(resolved, ['--version'], {
      cwd: path.dirname(resolved), windowsHide: true, timeout: 8_000, maxBuffer: 64 * 1024,
    })
    version = (stdout || stderr).trim()
  } catch {
    throw new Error('This file did not complete the AutoDock Vina version check.')
  }
  if (!/^AutoDock Vina[^\r\n]{0,147}$/.test(version) || sha256 !== await fingerprint()) {
    throw new Error('This file did not report a valid AutoDock Vina version or changed during validation.')
  }
  return { schema: 1, path: resolved, sha256, version } as const
}

export async function saveVinaFile(settingsPath: string, file: string) {
  const settings = await inspectVinaFile(file)
  const temporary = `${settingsPath}.${randomUUID()}.tmp`
  try {
    await writeFile(temporary, JSON.stringify(settings) + '\n', { flag: 'wx', mode: 0o600 })
    await rename(temporary, settingsPath)
  } finally {
    await unlink(temporary).catch(() => undefined)
  }
  return settings.version
}

export async function resetVinaFile(settingsPath: string) {
  try {
    await unlink(settingsPath)
  } catch (reason) {
    if ((reason as NodeJS.ErrnoException).code !== 'ENOENT') throw reason
  }
}
