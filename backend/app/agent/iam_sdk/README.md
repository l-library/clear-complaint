# Huawei API Gateway 官方签名 SDK 2.0.7（vendored，勿改）

来源：华为云 API 签名 SDK（Python），版本 2.0.7，仅标准库实现（copy/re/sys/
hashlib/hmac/binascii/datetime/urllib.parse）。独立叙述子流的 IAM AK/SK 签名
（V11-HMAC-SHA256）用它完成，见 `app/agent/narrative_client.py`。

**字节级不改**：这是安全关键代码，任何文件不做任何格式化或重构；ruff 与 mypy
都在 `pyproject.toml` 里排除了本目录。入仓时逐文件核对过交接包
`SHA256SUMS.json` 的 SHA-256（核对结果记录在引入提交的提交说明里）：

| 文件 | SHA-256 |
| --- | --- |
| `apig_sdk/__init__.py` | `bd3071de0941442cd399941448b39db0b1d583f7d9b8f0effa741e8b7a8b1c39` |
| `apig_sdk/signer.py` | `0e30c712aeca9bf36ecc04e6554335dd4b3e946c9bca01fa6b321189b6c1e62d` |
| `apig_sdk/signer_v11.py` | `ebd43299b7530c18eddbc4cf0ab3727be2cef2d6110a92bb738bde75df29afac` |
| `apig_sdk/sm3_hash.py` | `869afed4714fca902d145764b0e240091461e8b4418a4cb4dd6826c642ac0708` |

`licenses/license-requests` 是上游随包携带的 Apache License 2.0 许可证副本
（上游仓库结构如此），保留原样。
