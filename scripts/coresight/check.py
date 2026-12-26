#!/usr/bin/env python3
"""Check the SM8750 trace chain in the signed, depmod-processed module layer."""
from pathlib import Path
import subprocess
import sys


# Catch missing Kconfig selections that turn real calls into inline stubs.
IMPORTS = {
    "coresight-stm.ko": {"stm_register_device"},
    "coresight-uetm.ko": {"get_qcom_scmi_device", "sun_etr_atid"},
    "coresight-remote-etm.ko": {"coresight_qmi_remote_etm_enable",
                                "coresight_trace_id_get_static_system_id", "sun_etr_atid"},
    "coresight-tmc-sec.ko": {"sun_etr_reserve", "qcom_scm_assign_mem", "coresight_qmi_etr_assign"},
    "coresight-qmi.ko": {"qmi_send_request"},
}


def check(layer, stock):
    def names(path):
        return [Path(line).name for line in path.read_text().splitlines() if line.strip()]

    expected = {m for m in names(stock / "vendor_dlkm.load") if m.startswith("coresight")}
    deps = {}
    for line in (layer / "modules.dep").read_text().splitlines():
        mod, _, providers = line.partition(":")
        deps[Path(mod).name] = {Path(p).name for p in providers.split()}
    # Android resolves dependencies for first-stage roots. k618_load then
    # inserts individual .ko files in order without resolving dependencies.
    early = set(names(layer / "modules.load"))
    early.update({d for m in early for d in deps.get(m, ())})
    batch = names(layer / "k618_batch.load")
    for m in sorted(expected):
        if not (layer / m).is_file() or m not in deps:
            raise ValueError(f"{m} missing from layer or modules.dep")
        if m in early:
            continue
        if batch.count(m) != 1:
            raise ValueError(f"{m} must appear once in the batch")
        missing = deps[m] - early - set(batch[:batch.index(m)])
        if missing:
            raise ValueError(f"{m} loaded before {sorted(missing)}")
    for m, symbols in IMPORTS.items():
        output = subprocess.check_output(["llvm-nm", "-u", str(layer / m)], text=True)
        missing = symbols - {line.split()[-1] for line in output.splitlines() if line.strip()}
        if missing:
            raise ValueError(f"{m} lacks required imports {sorted(missing)}")
    print(f"CoreSight: {len(expected)} stock modules, dependencies and imports verified")


if __name__ == "__main__":
    try:
        check(Path(sys.argv[1]), Path(sys.argv[2]))
    except ValueError as exc:
        sys.exit(f"CoreSight: {exc}")
