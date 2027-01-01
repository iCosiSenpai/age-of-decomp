"""The uniform blocks of a submission are copied by the recorder thread (vk_rec.c rec_copy, vk_usnap.c), which has nothing to
do while the replay starts. The copy must be whole before the part that reads it goes to the GPU, for every part of a split
submission, and be made at once where no recorder runs (AMD's own driver). The submission and split code of vk_sync.c and
the recorder are the production code, with a driver that looks at the copies when it is given a part. No GPU."""
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402
import test_part_not_ended as part  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SEEN = "CHECK(n==1);submits++;"
LOOK = r"""
#define RANGES 40
static uint8_t *from[RANGES],*to[RANGES];
static size_t bytes[RANGES];
static int queued;
static void at_submit(void) {for(int i=0;i<queued;i++)CHECK(!memcmp(from[i],to[i],bytes[i]));}
"""
MAIN = r"""
static void copy_some(int upto) {
    for(;queued<upto;queued++) {
        size_t n=bytes[queued]=(size_t)1+(size_t)queued*queued*2311;   // up to 3.5 MiB, unaligned lengths
        from[queued]=malloc(n);to[queued]=calloc(1,n);CHECK(from[queued] && to[queued]);
        for(size_t k=0;k<n;k++)from[queued][k]=(uint8_t)(k*7+queued+1);
        rec_copy(to[queued],from[queued],n);
        if(!strcmp(recorder,"direct"))CHECK(!memcmp(from[queued],to[queued],n));
    }
}
static int record(VkCommandBuffer cb,uint64_t fence,uint64_t ticks,void *arg) {
    (void)ticks;(void)fence;
    copy_some(RANGES/2);
    if(!strcmp(recorder,"recorder")) {CHECK(memcmp(from[RANGES/2-1],to[RANGES/2-1],bytes[RANGES/2-1]));open_consumer_gate();}   // held: not made yet
    int split=*(int *)arg;
    vkCmdDispatch(cb,1,1,1);
    if(split) {
        VkCommandBuffer next=split==1?vk_sync_split():vk_sync_split_wait();CHECK(next!=cb);
        copy_some(RANGES);
        vkCmdDispatch(next,1,1,1);
    }
    return 1;
}
int main(int argc,char **argv) {   // recorder|direct, how the submission is split
    CHECK(argc==3);recorder=argv[1];int split=atoi(argv[2]);
    CHECK(vk_sync_submit_record(record,&split,0)==99 && submits==1+(split!=0));
    at_submit();
    puts("every copy was whole");return 0;
}
"""


@unittest.skipUnless(part.CC.is_file() and (part.INCLUDE / "vulkan/vulkan.h").is_file(),
                     "no C compiler or no Vulkan headers (aod_toolchain.GPU_CC, GPU_DEPS)")
class RecorderCopy(unittest.TestCase):
    def test_a_part_goes_to_the_gpu_with_its_copies_made(self):
        code = part.source()
        self.assertIn(SEEN, code)
        code = code.replace(part.MAIN, MAIN).replace(SEEN, "CHECK(n==1);at_submit();submits++;")
        code = code.replace("VKAPI_ATTR VkResult VKAPI_CALL vkQueueSubmit2(", LOOK + "VKAPI_ATTR VkResult VKAPI_CALL vkQueueSubmit2(", 1)
        recorder = (ROOT / "runtime/vk_rec.c").read_text(encoding="utf-8")
        calls = set(re.findall(r"\bvkCmd[A-Z]\w+", recorder)) | {"vkCmd" + n for n in re.findall(r"^FIXED\((\w+),", recorder, re.M)}
        with tempfile.TemporaryDirectory(prefix="aod-rec-copy-") as folder:
            out = Path(folder)
            (out / "fixture.c").write_text(code, encoding="utf-8")
            (out / "driver.c").write_text("".join(f"void {c}(void) {{}}\n" for c in sorted(calls)), encoding="utf-8")
            exe = out / ("fixture" + aod_toolchain.EXE)
            built = subprocess.run([str(part.CC), "-std=gnu11", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused",
                                    "-Wno-missing-field-initializers", "-march=x86-64-v3", "-I", str(ROOT / "runtime"),
                                    "-I", str(part.INCLUDE), "-I", str(part.INCLUDE / "vma"), str(out / "fixture.c"),
                                    str(out / "driver.c"), str(ROOT / "runtime/vk_rec.c"), "-o", str(exe),
                                    *([] if aod_toolchain.WINDOWS else ["-pthread"])],
                                   capture_output=True, text=True, encoding="utf-8", errors="replace")
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            for who in ("direct", "recorder"):
                for split in (0, 1, 2):                      # whole; two parts; two parts, the first waited for
                    with self.subTest(recorder=who, split=split):
                        run = subprocess.run([str(exe), who, str(split)], capture_output=True, text=True, timeout=30)
                        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                        self.assertIn("every copy was whole", run.stdout)


if __name__ == "__main__":
    unittest.main()
