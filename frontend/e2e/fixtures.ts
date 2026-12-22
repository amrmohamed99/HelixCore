/* ================================================================
   Electron Test Fixtures — launch Helix Core for E2E testing
   Worker-scoped: ONE Electron app per worker (= 1 for serial).
   Each test gets a `page` pointing at the main renderer window.
   ================================================================ */

import { test as base, type Page } from '@playwright/test'
import { _electron as electron, type ElectronApplication } from 'playwright'
import path from 'path'
import fs from 'fs'
import net from 'net'

/** Absolute path to the built Electron main entry */
const MAIN_JS = path.resolve(__dirname, '..', 'dist-electron', 'main.js')
const TEST_RESULTS_DIR = path.resolve(__dirname, '..', 'test-results')
const requestedExecutable = process.env.HELIX_E2E_EXECUTABLE
const backendPort = 8299

async function assertUnusedBackendPort() {
  await new Promise<void>((resolve, reject) => {
    const probe = net.createServer()
    probe.once('error', error => reject(new Error(`Desktop test requires an unused local backend port (${backendPort}): ${error.message}`)))
    probe.listen({ host: '127.0.0.1', port: backendPort, exclusive: true }, () => {
      probe.close(error => error ? reject(error) : resolve())
    })
  })
}

async function waitForUnusedBackendPort(timeoutMs = 10_000) {
  const deadline = Date.now() + timeoutMs
  let lastError: unknown
  while (Date.now() < deadline) {
    try {
      await assertUnusedBackendPort()
      return
    } catch (error) {
      lastError = error
      await new Promise(resolve => setTimeout(resolve, 250))
    }
  }
  throw lastError instanceof Error ? lastError : new Error('Backend port did not become available')
}

/**
 * Find the main BrowserWindow (not the splash).
 * The main window loads index.html which contains the React app.
 * The splash window loads splash.html.
 */
async function getMainWindow(app: ElectronApplication, timeout = 45_000): Promise<Page> {
  const deadline = Date.now() + timeout

  while (Date.now() < deadline) {
    const windows = app.windows()
    for (const win of windows) {
      const url = win.url()
      // Main window loads index.html (production) or localhost (dev)
      if (url.includes('index.html') || url.includes('localhost')) {
        // Wait for React to hydrate
        try {
          await win.waitForSelector('[data-tour="titlebar-logo"]', { timeout: 15_000 })
          return win
        } catch {
          // Not ready yet, keep trying
        }
      }
    }
    await new Promise((r) => setTimeout(r, 1000))
  }

  // Fallback: return whatever window we have
  const windows = app.windows()
  if (windows.length > 0) return windows[windows.length - 1]
  throw new Error('No Electron windows found within timeout')
}

/**
 * Extended Playwright fixtures with worker-scoped Electron app.
 * The app launches ONCE and is shared across all tests in the worker.
 */
export const test = base.extend<
  { page: Page },
  { electronApp: ElectronApplication; mainPage: Page }
>({
  /* Worker-scoped: app launches once for all tests */
  electronApp: [
    async ({}, use) => {
      const executablePath = requestedExecutable ? path.resolve(requestedExecutable) : undefined
      if (executablePath && !fs.statSync(executablePath, { throwIfNoEntry: false })?.isFile()) {
        throw new Error(`HELIX_E2E_EXECUTABLE is not a file: ${executablePath}`)
      }
      await assertUnusedBackendPort()
      // Fresh profiles isolate both Chromium and Helix workspace settings.
      fs.mkdirSync(TEST_RESULTS_DIR, { recursive: true })
      const resolvedUserData = fs.mkdtempSync(path.join(TEST_RESULTS_DIR, 'electron-user-data-'))

      const app = await electron.launch({
        executablePath,
        args: [
          `--user-data-dir=${resolvedUserData}`,
          '--disable-gpu',
          /* Restricted Windows runners can deny Chromium child sandboxes
             access to the workspace-hosted Electron distribution and local
             file:// renderer. This affects only the automated test process;
             production BrowserWindows retain sandbox: true. */
          '--no-sandbox',
          ...(executablePath ? [] : [MAIN_JS]),
        ],
        env: {
          ...process.env,
          NODE_ENV: 'production',
          HELIX_E2E_TESTING: '1',
          HELIX_E2E_OWN_BACKEND: '1',
        },
        timeout: 60_000,
      })
      try {
        const packaged = await app.evaluate(({ app: mainApp }) => mainApp.isPackaged)
        if (packaged !== Boolean(executablePath)) throw new Error('Electron launch did not match the requested development/package mode.')
        await use(app)
      } finally {
        const child = app.process()
        const isExited = () => child.exitCode !== null || child.signalCode !== null
        const exited = new Promise<void>(resolve => {
          if (isExited()) resolve()
          else child.once('exit', () => resolve())
        })
        const waitForExit = async (ms: number) => {
          let timer: ReturnType<typeof setTimeout> | undefined
          try { await Promise.race([exited, new Promise<void>(resolve => { timer = setTimeout(resolve, ms) })]) }
          finally { clearTimeout(timer) }
        }
        // Request an Electron quit before tearing down its Playwright transport.
        void app.evaluate(({ app: mainApp }) => { setImmediate(() => mainApp.quit()) })
          .catch(() => { /* Check the owned process below. */ })
        await waitForExit(8_000)
        if (!isExited()) { child.kill(); await waitForExit(5_000) }
        if (!isExited()) throw new Error('The test-owned Electron process did not exit.')
        await waitForUnusedBackendPort()
      }
    },
    { scope: 'worker' },
  ],

  /* Worker-scoped: find the main renderer window once */
  mainPage: [
    async ({ electronApp }, use) => {
      const page = await getMainWindow(electronApp)
      await use(page)
    },
    { scope: 'worker' },
  ],

  /* Test-scoped: each test gets the same page, navigated to Dashboard */
  page: async ({ mainPage }, use) => {
    /* Exercise the real dismissal controls so React state and localStorage stay
       synchronized. Removing overlay DOM directly leaves the component mounted
       and allows it to intercept later navigation after a re-render. */
    // GuidedTour is mounted later in Layout and therefore sits above the
    // onboarding dialog; dismiss it first so it cannot intercept the click.
    const tourSkip = mainPage.getByRole('button', { name: 'Skip tour' })
    if (await tourSkip.isVisible().catch(() => false)) {
      await tourSkip.click()
    }
    const onboardingSkip = mainPage.getByRole('button', { name: 'Skip intro' })
    if (await onboardingSkip.isVisible().catch(() => false)) {
      await onboardingSkip.click()
    }

    await mainPage.evaluate(() => {
      window.location.hash = '#/dashboard'
    })
    await mainPage
      .getByRole('heading', { name: /Mission Control/ })
      .first()
      .waitFor({ state: 'visible', timeout: 10_000 })
    await use(mainPage)
  },
})

export { expect } from '@playwright/test'
