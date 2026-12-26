# 第三方组件许可声明

本项目（LOL 黑名单助手）**自身采用 MIT 许可证**，见 [LICENSE](LICENSE)。

但它运行/分发时会用到第三方组件，那些组件各自的许可证保持不变，不受本项目 MIT 影响。

## 运行期依赖

| 组件 | 版本 | 许可证 |
|---|---|---|
| requests | 2.34.2 | Apache-2.0 |
| psutil | 7.2.2 | BSD-3-Clause |
| **pystray** | 0.19.5 | **LGPL-3.0-or-later** |
| Pillow | 12.3.0 | MIT-CMU (HPND) |
| fastapi | 0.141.1 | MIT |
| uvicorn | 0.52.4 | BSD-3-Clause |
| starlette | 1.6.0 | BSD-3-Clause |
| pydantic | 2.13.5 | MIT |
| anyio / h11 / urllib3 / charset-normalizer | — | MIT |
| certifi | 2026.7.22 | MPL-2.0 |
| idna / click | — | BSD-3-Clause |

（可选依赖 `mcp` 为 MIT。完整清单以 `requirements.txt` / `requirements-mcp.txt` 为准。）

## 关于打包分发（这一节很重要）

`Releases` 里提供的 Windows 可执行程序由 **PyInstaller** 打包，会把上述依赖以二进制形式
一并打进去（在 exe 旁边的 `_internal\` 目录里）。其中需要你知道的是：

**pystray 采用 LGPL-3.0-or-later。** 依据 LGPL 第 4 条，接收方有权自行获取该组件源码
并替换/重新链接。本项目已满足这一点——不修改 pystray，且它直接从 PyPI 现取：

- pystray 源码：<https://github.com/moses-palmer/pystray>
- LGPL-3.0 全文：<https://www.gnu.org/licenses/lgpl-3.0.html>
- 想换掉它：改 `requirements.txt` 后按 README 里的方式重新执行 `tools/build_exe.py` 即可

**PyInstaller 自身是 GPLv2-or-later**，但它带有例外条款，明确允许用它来打包和分发
非自由（包括商业）程序。本项目仅把它当构建工具使用，不分发 PyInstaller 本身。

## 结论

- 只使用**源码**：MIT，随便用。
- 使用**打包好的 exe**：仍是 MIT，但其中包含 LGPL-3.0 的 pystray（上面已说明如何替换），
  其余为 MIT / BSD / Apache / MPL 的宽松许可组件。
