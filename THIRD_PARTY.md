# 第三方组件与归属 / Third-party notices

PassPoint.agent 由凌云天纵开发。团队自有源码采用 [Apache-2.0](LICENSE)，品牌素材详见 [NOTICE](NOTICE)。以下条款适用于相应第三方组件。

Windows x64 便携包内置 Python 3.13.17 及以下依赖。CPython 的完整许可文件位于 `runtime/LICENSE.txt`，各 Python 依赖的原始许可和通知位于 `deps/*-*.dist-info/`。应随组件保留这些文件。

| 便携包组件 | 版本 | 声明的许可 |
| --- | --- | --- |
| CPython | 3.13.17 | [Python Software Foundation License](https://docs.python.org/3.13/license.html) 和随包条款 |
| annotated-doc | 0.0.7 | MIT |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.16.0 | MIT |
| certifi | 2026.11.20 | MPL-2.0。组件源码和发行材料见 [certifi 项目](https://github.com/certifi/python-certifi) 和 [对应发行版本](https://pypi.org/project/certifi/2026.11.20/) |
| cffi | 2.1.1 | MIT-0 |
| click | 8.5.1 | BSD-3-Clause |
| cryptography | 51.0.1 | Apache-2.0 或 BSD-3-Clause |
| FastAPI | 0.168.1 | MIT |
| h11 | 0.16.0 | MIT |
| httpcore | 1.0.9 | BSD-3-Clause |
| HTTPX | 0.29.0 | BSD-3-Clause |
| idna | 3.22 | BSD-3-Clause |
| lxml | 6.2.1 | BSD 风格许可及二进制依赖声明，见随包通知 |
| opentelemetry-api | 1.46.1 | Apache-2.0 |
| pycparser | 3.12 | BSD-3-Clause |
| Pydantic | 2.14.4 | MIT |
| pydantic-core | 2.50.5 | MIT |
| pypdf | 7.4.0 | BSD-3-Clause |
| python-docx | 1.2.0 | MIT |
| python-multipart | 0.0.34 | Apache-2.0 |
| Starlette | 1.10.0 | BSD-3-Clause |
| typing-extensions | 4.16.0 | PSF-2.0 |
| typing-inspection | 0.4.5 | MIT |
| Uvicorn | 0.57.0 | BSD-3-Clause |

源码回归和旧版资料解析 CLI 还有 `requirements.txt` 中声明的 pdfplumber（MIT）、pypdfium2（其 wheel 含 Apache-2.0、BSD-3-Clause、CC-BY-4.0 和 PDFium 二进制声明）、Pillow（MIT-CMU）及传递依赖。这些组件由源码安装环境获取，当前 Windows 便携包使用应用自带的 pypdf 文本解析链路。

`astrometric/_material_parser.py` 源自凌云天纵的资料解析实验。`examples/` 包含团队编写的合成用例。
