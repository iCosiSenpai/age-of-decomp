"""A first start with FSR Quality and without AMD's DLLs: the prewarm thread (vk_init -> vk_ffx_init) and the main thread
(res_init) both call vk_ffx_fetch_blocking (runtime/vk_ffx_fetch_win.c). Both must come back with both files in place:
in 0.4.5 they write one <dll>.part, one of the two fails, and FSR is off for the session while the scene is drawn small.
Without a way to the files both come back without them, after one try. A server on 127.0.0.1 with two made-up files; the
runtime's own source with that address and those sums."""
import hashlib
import http.server
import os
from pathlib import Path
import re
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = r'''
#include <windows.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "vk_ffx_fetch.h"
#include "platform/platform.h"
void rt_log(const char *fmt, ...) { va_list a; va_start(a, fmt); vprintf(fmt, a); va_end(a); printf("\n"); }
int plat_exe_path(char *o, size_t c) { return GetModuleFileNameA(NULL, o, (DWORD)c) > 0; }
int plat_thread_spawn(void (*fn)(void *), void *a, const char *n, size_t s) { (void)n, (void)s; fn(a); return 1; }   // the menu's: waited for here
static int there(void) {
    char p[1100];
    for (int i = 0; i < 2; i++) {
        plat_exe_path(p, sizeof p);
        strcpy(strrchr(p, '\\') + 1, i ? "amd_fidelityfx_upscaler_vk.dll" : "amd_fidelityfx_loader_vk.dll");
        if (GetFileAttributesA(p) == INVALID_FILE_ATTRIBUTES) return 0;
    }
    return 1;
}
static DWORD WINAPI caller(void *arg) {
    int *r = arg;
    r[0] = vk_ffx_fetch_blocking();
    r[1] = there();
    return 0;
}
int main(int argc, char **argv) {
    int a[2], b[2];
    if (argc > 1 && !strcmp(argv[1], "menu")) {   // the download at the start fails; the player chooses FSR again, and once more
        caller(a);
        int was = vk_ffx_fetch_state();
        vk_ffx_fetch_async();
        b[0] = vk_ffx_fetch_state(), b[1] = there();
        vk_ffx_fetch_async();
        printf("MENU %d %d, %d %d, %d\n", a[0], was, b[0], b[1], vk_ffx_fetch_state());
        return 0;
    }
    HANDLE h = CreateThread(NULL, 0, caller, a, 0, NULL);
    Sleep((DWORD)atoi(argc > 1 ? argv[1] : "0"));
    caller(b);
    WaitForSingleObject(h, INFINITE);
    printf("RESULT %d %d %d %d\n", a[0], a[1], b[0], b[1]);
    return 0;
}
'''


@unittest.skipUnless(os.name == "nt" and aod_toolchain.gpu_fixtures(), "Windows and the toolchain's compiler are required")
class FetchRaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-ffx-")
        folder = Path(cls.tmp.name)
        cls.files = {"amd_fidelityfx_loader_vk.dll": b"loader " * 6000, "amd_fidelityfx_upscaler_vk.dll": b"upscaler" * 400000}

        cls.asked, cls.away = [], False

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                cls.asked.append(self.path)
                if cls.away:
                    cls.away = cls.away == "always"   # else only this time
                    return self.send_error(404)
                data = cls.files[self.path.lstrip("/")]
                time.sleep(0.1)
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                for i in range(0, len(data), 65536):
                    self.wfile.write(data[i:i + 65536])
                    time.sleep(0.008)

            def log_message(self, *args):
                pass

        class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                pass

        cls.server = Server(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        source = (ROOT / "runtime/vk_ffx_fetch_win.c").read_text(encoding="utf-8")
        source, n = re.subn(r'#define SDK_RAW "[^"]*"', f'#define SDK_RAW "http://127.0.0.1:{cls.server.server_port}/"', source)
        assert n == 1
        for name, data in cls.files.items():
            source, n = re.subn(r'\{"' + re.escape(name) + r'", "[0-9a-f]{64}"\}',
                                '{"' + name + '", "' + hashlib.sha256(data).hexdigest() + '"}', source)
            assert n == 1
        (folder / "fetch.c").write_text(source, encoding="utf-8")
        (folder / "main.c").write_text(FIXTURE, encoding="utf-8")
        cls.exe = folder / "race.exe"
        p = subprocess.run([str(aod_toolchain.GPU_CC), "-std=gnu11", "-O1", "-w", "-march=x86-64-v3", "-D_WIN32_WINNT=0x0A00",
                            "-I", str(ROOT / "runtime"), str(folder / "fetch.c"), str(folder / "main.c"), "-lbcrypt",
                            "-o", str(cls.exe)], capture_output=True, text=True, timeout=120)
        assert p.returncode == 0, p.stderr

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.tmp.cleanup()

    def test_both_callers_of_a_first_start_get_both_files(self):
        for apart in (0, 60, 150, 300):
            with self.subTest(milliseconds_apart=apart):
                run = Path(self.tmp.name) / f"start-{apart}"
                run.mkdir()
                shutil.copy(self.exe, run)
                (run / "amd_fidelityfx_loader_vk.dll.part").write_bytes(b"cut off")   # 0.4.5's
                (run / "amd_fidelityfx_upscaler_vk.dll.4711.part").write_bytes(b"of a game that was restarted")
                out = subprocess.run([str(run / self.exe.name), str(apart)], capture_output=True, text=True, timeout=60).stdout
                self.assertIn("RESULT 1 1 1 1", out, "fetch and files there, for the device's thread and for res_init")
                self.assertEqual(sorted(p.name for p in run.iterdir() if p.suffix != ".exe"), sorted(self.files))

    def test_files_that_cannot_be_had_are_asked_for_once_a_start(self):
        run = Path(self.tmp.name) / "away"
        run.mkdir()
        shutil.copy(self.exe, run)
        self.asked.clear()
        type(self).away = "always"
        try:
            out = subprocess.run([str(run / self.exe.name), "100"], capture_output=True, text=True, timeout=60).stdout
        finally:
            type(self).away = False
        self.assertIn("RESULT 0 0 0 0", out)
        self.assertEqual(self.asked, ["/amd_fidelityfx_loader_vk.dll"], out)
        self.assertEqual([p.name for p in run.iterdir()], [self.exe.name])

    def test_choosing_fsr_again_in_the_menu_tries_a_failed_download_again(self):
        run = Path(self.tmp.name) / "again"
        run.mkdir()
        shutil.copy(self.exe, run)
        self.asked.clear()
        type(self).away = "once"
        out = subprocess.run([str(run / self.exe.name), "menu"], capture_output=True, text=True, timeout=60).stdout
        self.assertIn("MENU 0 3, 2 1, 2", out, "failed, then done with both files there, and not asked for a third time")
        self.assertEqual(self.asked, ["/amd_fidelityfx_loader_vk.dll", "/amd_fidelityfx_loader_vk.dll", "/amd_fidelityfx_upscaler_vk.dll"], out)


if __name__ == "__main__":
    unittest.main()
