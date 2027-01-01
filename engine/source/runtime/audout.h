// Original host AudioOut adapter. Wire ABI follows public libnx audout.c/h.
#pragma once
#include "ipc.h"
void audout_manager_handler(IpcSession *s, const IpcRequest *rq, IpcResponse *rs);
void audout_summary(const char *tag);   // one line on how the sound did since the last call; nothing without a device
// The sound outputs there are now, for the in-game menu: their names as AUDIO_DEVICE keeps them (audio_device.h), one every
// `each` bytes of `names`; how many.
int audout_output_names(char *names, size_t each, int max);
