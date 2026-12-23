import sys

sys.stdout.reconfigure(encoding="utf-8")
from app.mcp_flow import _enforce_root_size

code = '''<template>
  <div class="flex flex-row gap-[143px] w-full">
    <span>x</span>
  </div>
</template>
'''
out, ok = _enforce_root_size(code, 908, 722)
print("patched:", ok)
print(out)

code2 = '''<template>
  <div class="w-[1214px] h-[756px] bg-[#FFFFFF] rounded-[16px] p-[24px]">y</div>
</template>
'''
out2, ok2 = _enforce_root_size(code2, 470, 332)
print("patched2:", ok2)
print(out2)
