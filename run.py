"""Starts the app. Use start.bat on Windows."""
import os
import threading
import webbrowser

import uvicorn

from app.main import app, detect_host_ip

PORT = int(os.environ.get("CERJE_PORT", 8080))

if __name__ == "__main__":
    print(f"\n  Players open:  http://{detect_host_ip()}:{PORT}")
    print(f"  Admin page:    http://localhost:{PORT}/admin")
    print("\n  Keep this window open. Press Ctrl+C to stop the app.\n")
    if os.environ.get("CERJE_BROWSER", "1") == "1":
        threading.Timer(1.5, webbrowser.open, (f"http://localhost:{PORT}/admin",)).start()
    # proxy_headers=False: players are recognised by address, so a request must not be able to fake one.
    uvicorn.run(app, host="0.0.0.0", port=PORT, proxy_headers=False, log_level="warning")
