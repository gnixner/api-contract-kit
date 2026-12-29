"""Generate disposable project material. No profile source is checked in."""
import json
from pathlib import Path


def create_profile(folder, pid):
    folder.mkdir(parents=True)
    meta = {"schemaVersion": 1, "id": pid, "name": "示例项目", "version": "1.0.0",
            "entry": "PROFILE.md", "compatibleCore": ">=1.2.0 <2.0.0", "changes": ["初始版本"]}
    (folder / "profile.json").write_text(json.dumps(meta), encoding="utf8")
    (folder / "PROFILE.md").write_text("# 示例项目\n\n## 特性\n\n核查预约取消与授权边界及错误恢复。\n", encoding="utf8")
    for name in ("contract-conventions", "consumer", "provider", "evidence", "maintenance", "CHANGELOG"):
        (folder / (name + ".md")).write_text("# 预约\n\n仅测试虚构的预约规则。\n", encoding="utf8")
    return folder
