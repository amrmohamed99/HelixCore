"""
Helix Core 1.0.0 — Backend entry point.

Production entry point for frozen (PyInstaller) or development runs.
Configures TLS CA certificates and crash logging before starting FastAPI.
"""

import sys
import os

# When frozen (Nuitka --standalone or PyInstaller), add bundle root to sys.path
if getattr(sys, "frozen", False):
    base = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    if base not in sys.path:
        sys.path.insert(0, base)

    # Set HELIX_TOOLS_DIR if not already set by Electron
    if "HELIX_TOOLS_DIR" not in os.environ:
        exe_dir = os.path.dirname(sys.executable)
        tools_candidate = os.path.join(exe_dir, "..", "tools")
        if os.path.isdir(tools_candidate):
            os.environ["HELIX_TOOLS_DIR"] = os.path.abspath(tools_candidate)

    # Frozen CPython on macOS compiles OpenSSL against a non-existent build path,
    # causing urllib HTTPS fetches (PubChem, RCSB, ChEMBL, etc.) to fail unless
    # SSL_CERT_FILE points at the bundled certifi CA store.
    try:
        import certifi
        ca_bundle = certifi.where()
        if ca_bundle and os.path.isfile(ca_bundle):
            os.environ.setdefault("SSL_CERT_FILE", ca_bundle)
            os.environ.setdefault("REQUESTS_CA_BUNDLE", ca_bundle)
    except Exception:
        pass

import uvicorn


def main() -> None:
    """Start the FastAPI server."""
    from backend.utils.guard import setup_crash_logging, logger
    setup_crash_logging()

    from backend.config import HOST, PORT
    host = os.environ.get("HELIX_HOST", HOST)
    port = int(os.environ.get("HELIX_PORT", str(PORT)))
    logger.info("Starting Helix Core backend on %s:%d", host, port)
    uvicorn.run(
        "backend.main:app",
        host=host,
        port=port,
        log_level="info",
    )

if __name__ == "__main__":
    main()
