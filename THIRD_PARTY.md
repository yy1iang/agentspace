# Bundled software

The standalone release combines separate upstream programs and a wrapper. Each component retains its own license and notices.

| Component | Upstream source and notices |
| --- | --- |
| Ubuntu Base and system packages | [Ubuntu Base](https://cdimage.ubuntu.com/ubuntu-base/releases/26.04/release/) and the [versioned Ubuntu source inventory](UBUNTU.md). The filesystem contains package notices in `/usr/share/doc` and shared licenses in `/usr/share/common-licenses`. |
| Mihomo v1.19.32 | [Source for this version](https://github.com/MetaCubeX/mihomo/tree/88dcbf7f1614a67c3b36b848ee3592dfa92ada36) · [Source archive](https://github.com/MetaCubeX/mihomo/archive/88dcbf7f1614a67c3b36b848ee3592dfa92ada36.tar.gz) · [License](https://github.com/MetaCubeX/mihomo/blob/v1.19.32/LICENSE) · [Upstream release](https://github.com/MetaCubeX/mihomo/releases/tag/v1.19.32). The bundled executable matches the decompressed `mihomo-linux-amd64-compatible-v1.19.32.gz` asset. |
| PyYAML | [Upstream project](https://github.com/yaml/pyyaml). The Python sources and license ship under `src/yaml/` in the release. |
| MetaCubeXD v1.281.1 | [Upstream release](https://github.com/MetaCubeX/metacubexd/releases/tag/v1.281.1) · [MIT license](agent-space/dashboard/MetaCubeXD-LICENSE). This optional dashboard is in the Git checkout only. |

The [packager](agent-space/installer/build.py) pins the compressed Ubuntu filesystem and decompressed Mihomo executable. See the [build guide](BUILD.md) for the build inputs and reproduction steps.
