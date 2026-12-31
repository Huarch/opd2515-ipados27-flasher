# License & Attribution — Build #70 Pure-Source Patchset (`patches/build70/`)

All files under `patches/build70/` are **pure UTF-8 unified text patches** (`0` binary hunks, `0` Apple IPSW/kernel/framework files, `0` OPPO/Qualcomm firmware blobs, `0` private keys or device identity records).

## License Separation

- **Repository Flasher Scripts, Agent Skill, Tests, and Documentation** (`skills/`, `tests/`, `README.md`): licensed under **MITNC-1.0** (see repository root [`LICENSE`](../../LICENSE)).
- **Build #70 Source Patches** (`patches/build70/*.patch`): derivative source patches against the upstream open-source projects below. Each `.patch` file retains its respective upstream SPDX license so downstream builders can apply and compile cleanly under upstream terms:

| Patch File | Upstream Repository | Pinned Base Commit | License |
| --- | --- | --- | --- |
| `opd2515-release.patch` | `GuangYiDing/OPPO-Pad-Mini-macOS-Release` | `a37fbc5ac46bce28b51e70884ec14977ab74fd40` | `BSD-2-Clause-Patent` |
| `unixnu.patch` | `GuangYiDing/UniXNU` | `d04083801401a720873e8facd3d19a2195b94182` | `BSD-2-Clause-Patent` (`patches/mesa/*`: `MIT`) |
| `adreno-metal.patch` | `GuangYiDing/AdrenoMetal` | `3259f3a09f7381f622c9a093380e07234a4061d7` | `MIT` |
| `adreno740.patch` | `UniXNU/Adreno740` | `fabdf173f4de125f4e5d09c961539658694e95f6` | `MIT` |
| `gop-framebuffer.patch` | `UniXNU/GopFramebuffer` | `2bb3503f0d6206a14011abe5104448e82700f19d` | `BSD-2-Clause-Patent` |
| `software-aes.patch` | `UniXNU/SoftwareAES` | `e060206f9128b40569edf12b46991828fa4633d3` | `BSD-2-Clause-Patent` |
| `xnu-prelink.patch` | `GuangYiDing/XnuPrelink` | `13de59f8d644a3748385f6f0757e0cb9cf4ba52f` | `BSD-2-Clause-Patent` |
| `air-nir.patch` | `UniXNU/AirNir` | `b356371a74cd158c2902f4886f373ebb0f833a36` | `MIT` |
| `apple-keystore-state.patch` | `UniXNU/AppleKeyStoreState` | `309cf58559f4671cc8541c9375440801a698c671` | `BSD-2-Clause-Patent` |
| `apple-auth-store.patch` | `UniXNU/AppleAuthStore` (vendored at `work/UniXNU/kits/AppleAuthStore`) | `d04083801401a720873e8facd3d19a2195b94182` | `BSD-2-Clause-Patent` |

## Upstream License Texts

### BSD-2-Clause-Patent

Redistribution and use in source and binary forms, with or without modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this list of conditions and the following disclaimer.
2. Redistributions in binary form must reproduce the above copyright notice, this list of conditions and the following disclaimer in the documentation and/or other materials provided with the distribution.

Subject to the terms and conditions of this license, each copyright holder and contributor hereby grants to those receiving rights under this license a perpetual, worldwide, non-exclusive, no-charge, royalty-free, irrevocable (except for failure to satisfy the conditions of this license) patent license to make, have made, use, offer to sell, sell, import, and otherwise transfer this software, where such license applies only to those patent claims, already acquired or hereafter acquired, licensable by such copyright holder or contributor that are necessarily infringed by:

(a) their Contribution(s) (the licensed copyrights of copyright holders and non-copyrightable additions of contributors, in source or binary form) alone; or

(b) combination of their Contribution(s) with the work of authorship to which such Contribution(s) was added by such copyright holder or contributor, if, at the time the Contribution is added, such addition causes such combination to be necessarily infringed. The patent license shall not apply to any other combinations which include the Contribution.

Except as expressly stated above, no rights or licenses from any copyright holder or contributor is granted under this license, whether expressly, by implication, estoppel or otherwise.

DISCLAIMER

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDERS OR CONTRIBUTORS BE LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

### MIT License

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN CONTRACT, TORT OR OTHERWISE, ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
