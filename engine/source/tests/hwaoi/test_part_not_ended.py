"""A part of a submission whose vkEndCommandBuffer had no memory left is not given to the GPU (tenth audit, finding 6 of
shaders-draws).

Vulkan leaves such a command buffer invalid, and up to 0.4.5 it was submitted all the same: nobody looked at the result.
Now the part is left out, the submission still signals its value (whoever waits for it goes on), the log says so and the
whole mirrors' memory is asked for. The submission and split code of runtime/vk_sync.c and the recorder of
runtime/vk_rec.c are the production code, with a driver that refuses. No GPU, no Vulkan loader.
"""
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent))   # aod_toolchain: where the compiler and deps are
import aod_toolchain  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
CC = aod_toolchain.GPU_CC
INCLUDE = aod_toolchain.GPU_DEPS / "include"
sys.path.insert(0, str(ROOT / "tests"))
from nvn2_compute_c0_test import function  # noqa: E402

HEAD = r"""
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
""" + aod_toolchain.GPU_SHIM_HEAD + r"""
#include "host.h"
#include "vk.h"
#include "platform/platform.h"
#define CHECK(x) do {if(!(x)){fprintf(stderr,"line %d: %s\n",__LINE__,#x);fixture_exit(1);}}while(0)
unsigned rt_trace;
VkCaps vk_caps;
int vk_memx_mode=1;
void vk_memx_bad(const char *f,int l,size_t n) {(void)f;(void)l;(void)n;CHECK(0);}
static const char *recorder;
const char *cfg_get(const char *k) {(void)k;return NULL;}
const char *cfg_value(const char *k) {(void)k;return "1";}
int cfg_int(const char *k) {(void)k;return 0;}
int rt_knob(const char *n,const char *d) {(void)d;return strcmp(n,"VK_RECORDER") || !strcmp(recorder,"recorder");}
int rt_ab(void) {return 1;}
uint32_t plat_cpu_usable(void) {return 1;}
void plat_thread_priority(int p) {(void)p;}
int plat_thread_priority_get(void) {return 0;}
void plat_mutex_lock(PlatMutex *m) {(void)m;}
void plat_mutex_unlock(PlatMutex *m) {(void)m;}
void plat_cond_broadcast(PlatCond *c) {(void)c;}
static int logs;
void rt_log(const char *fmt,...) {if(strstr(fmt,"did not end"))logs++;}
void rt_fatal(const char *fmt,...) {va_list a;va_start(a,fmt);printf("FATAL: ");vprintf(fmt,a);va_end(a);puts("");fflush(stdout);fixture_exit(70);}
""" + aod_toolchain.GPU_SHIM_THREADS + r"""
static VkCtx context;
VkCtx *vk_ctx(void) {return &context;}
void vk_crumb(VkCommandBuffer cb,int k,uint64_t n) {(void)cb;(void)k;(void)n;}
unsigned perf_replay_scope_begin(void) {return 0;}
void perf_replay_scope_end(unsigned r) {(void)r;}
uint64_t perf_begin(void) {return 0;}
void perf_end(int k,uint64_t t) {(void)k;(void)t;}
void perf_gpu_wait(uint64_t t) {(void)t;}
void perf_replay(uint64_t t) {(void)t;}
void vk_sync_start(void) {}
void vk_mem_dirty_submit(void) {}
void vk_mem_protect_until(uint64_t v) {(void)v;}
void vk_mem_shadow_sync(void) {}
void vk_mem_part_sent(void) {}
static int copies;
int vk_mem_mirror_pending(void) {return copies;}
void vk_mem_mirror_prologue(VkCommandBuffer cb) {(void)cb;copies=0;}
uint64_t vk_mem_sparse_flush(VkSemaphore *s) {(void)s;return 0;}
void vk_device_fault_report(VkResult r) {(void)r;}
void vk_queue_lock(void) {}
void vk_queue_unlock(void) {}
uint64_t vk_upload_flush(int wait) {(void)wait;return 0;}
static int asked,whole;
VkResult vk_mem_refused(VkResult r) {if(r==VK_ERROR_OUT_OF_DEVICE_MEMORY||r==VK_ERROR_OUT_OF_HOST_MEMORY)asked++;return r;}
int vk_mem_back_wanted(void) {return asked && whole;}

typedef struct {VkCommandBuffer cb;uint64_t fence;} CmdSlot;
static CmdSlot slots[8];
static int cur_slot=-1,claimed;
static uint64_t cur_fence,issued=98;
static PlatMutex sub_lock,st_lock;
static PlatCond cv_work;
static int ts_open(VkCommandBuffer cb) {(void)cb;return -1;}
static void ts_close(VkCommandBuffer cb,int p,uint64_t f,void *n) {(void)cb;(void)p;(void)f;(void)n;}
static void ts_begin(VkCommandBuffer cb) {(void)cb;}
static void ts_end(VkCommandBuffer cb,uint64_t f) {(void)cb;(void)f;}
static void ts_drop(void) {}
static int claim_slot(VkCtx *c,uint64_t f) {(void)c;CHECK(claimed<8);slots[claimed]=(CmdSlot){(VkCommandBuffer)(uintptr_t)(claimed+1),f};return claimed++;}
static CmdSlot *take_slot(VkCtx *c,uint64_t f) {cur_slot=claim_slot(c,f);return &slots[cur_slot];}
// The driver: a command buffer that did not end must never be submitted.
static int refuse_end=-1,ends,submits,signals,sent;   // the end refused, counted from 0
static uint8_t invalid[16];
VKAPI_ATTR VkResult VKAPI_CALL vkBeginCommandBuffer(VkCommandBuffer cb,const VkCommandBufferBeginInfo *i) {(void)cb;(void)i;return VK_SUCCESS;}
VKAPI_ATTR VkResult VKAPI_CALL vkEndCommandBuffer(VkCommandBuffer cb) {
    if(ends++!=refuse_end)return VK_SUCCESS;
    invalid[(uintptr_t)cb]=1;return VK_ERROR_OUT_OF_DEVICE_MEMORY;
}
VKAPI_ATTR VkResult VKAPI_CALL vkQueueSubmit2(VkQueue q,uint32_t n,const VkSubmitInfo2 *s,VkFence f) {
    (void)q;(void)f;CHECK(n==1);submits++;signals+=(int)s->signalSemaphoreInfoCount;
    for(uint32_t i=0;i<s->commandBufferInfoCount;i++) {
        uintptr_t cb=(uintptr_t)s->pCommandBufferInfos[i].commandBuffer;
        if(invalid[cb]) {printf("an invalid command buffer was submitted\n");fflush(stdout);fixture_exit(3);}
        sent++;
    }
    return VK_SUCCESS;
}
VKAPI_ATTR VkResult VKAPI_CALL vkCreateFence(VkDevice d,const VkFenceCreateInfo *i,const VkAllocationCallbacks *a,VkFence *f) {(void)d;(void)i;(void)a;*f=(VkFence)(uintptr_t)5;return VK_SUCCESS;}
VKAPI_ATTR void VKAPI_CALL vkDestroyFence(VkDevice d,VkFence f,const VkAllocationCallbacks *a) {(void)d;(void)f;(void)a;}
VKAPI_ATTR VkResult VKAPI_CALL vkWaitForFences(VkDevice d,uint32_t n,const VkFence *f,VkBool32 all,uint64_t t) {(void)d;(void)n;(void)f;(void)all;(void)t;return VK_SUCCESS;}
"""

MAIN = r"""
static int record(VkCommandBuffer cb,uint64_t fence,uint64_t ticks,void *arg) {
    (void)ticks;(void)fence;
    if(!strcmp(recorder,"recorder"))open_consumer_gate();
    int split=*(int *)arg;
    vkCmdDispatch(cb,1,1,1);
    if(split) {
        VkCommandBuffer next=split==1?vk_sync_split():vk_sync_split_wait();CHECK(next!=cb);
        vkCmdDispatch(next,1,1,1);
    }
    return 1;
}
int main(int argc,char **argv) {   // recorder|direct, the end refused, how the part is split, prologue, whole mirror
    CHECK(argc==6);recorder=argv[1];refuse_end=atoi(argv[2]);int split=atoi(argv[3]);copies=atoi(argv[4]);whole=atoi(argv[5]);
    int parts=1+(split!=0)+copies,refused=refuse_end>=0;
    CHECK(vk_sync_submit_record(record,&split,0)==99 && issued==99);   // the value is reached whatever is left out
    CHECK(ends==parts && submits==1+(split!=0) && signals==1);
    CHECK(sent==parts-refused && logs==refused && asked==refused);
    puts("submitted");return 0;
}
"""


def source():
    sync = (ROOT / "runtime/vk_sync.c").read_text(encoding="utf-8")
    names = ["static int part_end(", "static VkCommandBuffer prologue(", "static VkCommandBuffer split_impl(",
             "VkCommandBuffer vk_sync_split(", "VkCommandBuffer vk_sync_split_wait(", "uint64_t vk_sync_submit_record("]
    return HEAD + "\n".join(function(sync, name) for name in names if name in sync) + MAIN


@unittest.skipUnless(CC.is_file() and (INCLUDE / "vulkan/vulkan.h").is_file(),
                     "no C compiler or no Vulkan headers (aod_toolchain.GPU_CC, GPU_DEPS)")
class PartNotEnded(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="aod-part-end-")
        cls.addClassCleanup(cls.tmp.cleanup)
        out = Path(cls.tmp.name)
        (out / "fixture.c").write_text(source(), encoding="utf-8")
        recorder = (ROOT / "runtime/vk_rec.c").read_text(encoding="utf-8") + (ROOT / "runtime/vk_rec.h").read_text(encoding="utf-8")
        calls = set(re.findall(r"\bvkCmd[A-Z]\w+", recorder)) | {"vkCmd" + n for n in re.findall(r"^FIXED\((\w+),", recorder, re.M)}
        (out / "driver.c").write_text("".join(f"void {c}(void) {{}}\n" for c in sorted(calls)), encoding="utf-8")
        cls.exe = out / ("fixture" + aod_toolchain.EXE)
        built = subprocess.run([str(CC), "-std=gnu11", "-O1", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                                "-Wno-missing-field-initializers", "-march=x86-64-v3", "-I", str(ROOT / "runtime"),
                                "-I", str(INCLUDE), "-I", str(INCLUDE / "vma"), str(out / "fixture.c"), str(out / "driver.c"),
                                str(ROOT / "runtime/vk_rec.c"), "-o", str(cls.exe), *([] if aod_toolchain.WINDOWS else ["-pthread"])],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
        if built.returncode:
            raise AssertionError(built.stdout + built.stderr)

    def run_case(self, *case):
        run = subprocess.run([str(self.exe), *map(str, case)], capture_output=True, text=True, timeout=30)
        return run.returncode, run.stdout + run.stderr

    def test_an_invalid_part_is_left_out_and_the_value_still_signalled(self):
        for who in ("direct", "recorder"):
            for split in (0, 1, 2):                          # whole; two parts; two parts, the first waited for
                for refused in range(-1, 1 + (split != 0)):
                    with self.subTest(recorder=who, split=split, refused=refused):
                        code, out = self.run_case(who, refused, split, 0, 0)
                        self.assertEqual(code, 0, out)
                        self.assertIn("submitted", out)

    def test_copies_into_a_mirror_are_lost_only_when_the_mirror_goes_too(self):
        # the part ends first, then its prologue
        self.assertEqual(self.run_case("direct", -1, 0, 1, 1)[0], 0)
        code, out = self.run_case("direct", 1, 0, 1, 1)
        self.assertEqual(code, 0, out)
        code, out = self.run_case("direct", 1, 0, 1, 0)      # a partial mirror would keep the old bytes for good
        self.assertEqual(code, 70, out)
        self.assertIn("copies into video memory for value 99 did not end (-2)", out)


if __name__ == "__main__":
    unittest.main()
