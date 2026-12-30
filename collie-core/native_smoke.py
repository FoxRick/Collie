"""Exercise the actual Windows adapter only in a disposable hosted Windows job."""

import asyncio
import ctypes
import os
import subprocess
from pathlib import Path


async def main() -> None:
    if (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"
    ):
        raise RuntimeError("Requires an isolated GitHub-hosted runner")

    from collie_core.native_control import WindowsAdapter

    adapter = WindowsAdapter()
    user = ctypes.windll.user32
    user.FindWindowExW.restype = ctypes.c_void_p
    with subprocess.Popen(
        [str(Path(os.environ["SYSTEMROOT"]) / "System32" / "notepad.exe")]
    ) as app:
        try:

            async def own_editor():
                for _ in range(6):
                    if app.poll() is not None:
                        raise RuntimeError("Classic Notepad unavailable")
                    windows = (await adapter.call({"operation": "discover"}))["windows"]
                    matches = [w for w in windows if w["pid"] == app.pid]
                    if len(matches) == 1:
                        return matches[0]
                    await asyncio.sleep(0.5)
                raise RuntimeError("No supported editor in the new process")

            target = await own_editor()
            editor = user.FindWindowExW(target["hwnd"], 0, "Edit", None)
            if not editor or user.SendMessageW(editor, 14, 0, 0):
                raise RuntimeError("Expected an empty disposable editor")
            failed = []
            for operation in ("observe", "focus", "type"):
                print("Testing", operation, flush=True)
                try:
                    await adapter.call(
                        {
                            "operation": operation,
                            "target": target,
                            "text": "Collie test\r\n" * 300,
                        }
                    )
                except ValueError:
                    failed.append(operation)
                    print("Failed", operation, flush=True)
            if user.SendMessageW(editor, 14, 0, 0) < 3000:  # WM_GETTEXTLENGTH
                raise RuntimeError("Editor did not receive the test text")
            target = await own_editor()
            before = user.SendMessageW(editor, 206, 0, 0)  # EM_GETFIRSTVISIBLELINE
            print("Testing scroll", flush=True)
            await adapter.call(
                {
                    "operation": "scroll",
                    "target": target,
                    "direction": "up" if before else "down",
                }
            )
            if user.SendMessageW(editor, 206, 0, 0) == before:
                raise RuntimeError("Scroll did not change the first visible line")
            if failed:
                raise RuntimeError(f"Failed actions: {failed}")
        finally:
            if app.poll() is None:
                app.terminate()


if __name__ == "__main__":
    asyncio.run(main())
