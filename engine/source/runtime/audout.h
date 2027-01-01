// Original host AudioOut adapter. Wire ABI follows public libnx audout.c/h.
#pragma once
#include "ipc.h"
void audout_manager_handler(IpcSession *s, const IpcRequest *rq, IpcResponse *rs);
void audout_summary(const char *tag);   // one line on how the sound did since the last call; nothing without a device
