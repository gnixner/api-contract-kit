"""Import only a verified historical release, preserving its original bytes."""
import json
from . import ack_contract as contract

from .errors import ValidationFailed
from .util import check_version


def validated_site(engine, record, archive, owners):
    try:
        _, files = contract.verify_record(record, archive)
        registry = json.loads(files.pop("registry.json"))
        files.pop("SHA256SUMS")
        contract.check_metadata(registry, "registry")
        profiles = registry["profiles"]
        archived = registry.get("archivedProfiles", {})
        if not isinstance(owners, dict) or owners.keys() != profiles.keys():
            raise ValidationFailed("须逐项指定现有配置的所有者")
        if not all(isinstance(owner, str) for owner in owners.values()):
            raise ValidationFailed("所有者必须为账号 ID")
        for pid, move in registry.get("replacements", {}).items():
            contract.ident(pid)
            if pid in profiles or move["replacement"] not in profiles:
                raise ValidationFailed("迁移关系无效")
        for pid, group in [("core", registry["core"]), *profiles.items(), *archived.items()]:
            if group is not registry["core"]:
                contract.ident(pid)
                if pid in ("core", "generic") or pid in profiles and pid in archived:
                    raise ValidationFailed("历史配置 ID 冲突")
            if group["latest"] != max(group["versions"], key=check_version):
                raise ValidationFailed("历史最新版本不符")
            for version, entry in group["versions"].items():
                path = entry["url"]
                prefix = "core" if pid == "core" else "profiles/" + pid
                filename = ("api-contract-kit" if pid == "core" else pid) + "-" + version + ".zip"
                if path != f"{prefix}/{version}/{filename}":
                    raise ValidationFailed("历史包路径不符")
                if pid == "core":
                    if engine._validate_core_zip(files[path]) != version:
                        raise ValidationFailed("核心版本不符")
                else:
                    content = contract.unpack(files[path])
                    contract.check_disclosure(content, historical=True)
                    meta = contract.decode(content["profile.json"])
                    if (meta["id"], meta["version"], meta["compatibleCore"]) != (
                            pid, version, entry["compatibleCore"]):
                        raise ValidationFailed("历史包元数据不符")
        return registry, files
    except contract.DisclosureError as exc:
        raise ValidationFailed(str(exc), "privacy_violation") from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise ValidationFailed("历史记录或包内容无效") from exc
