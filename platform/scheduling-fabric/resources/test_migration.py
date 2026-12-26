from test_controller import controller


def test_migration_reports_soft_limits_but_restores_capacity():
    gib = 1024**3
    node = {"status": {"conditions": [{"type": "Ready", "status": "True"}],
                       "allocatable": {"cpu": "4"}}}
    disk = dict(size=295*gib, available=43*gib, readonly=0, deviceError=0)
    sample = dict(mounts={("/", "/dev/root", "ext4"): disk},
                  memoryTotal=8*gib, memoryAvailable=2*gib, cpuRatio=0.99)
    def evaluate(closed=True):
        return controller.capacity_window(node, sample, {"cpu": 3.9}, closed, migration=True)
    assert controller.capacity_window(node, sample)[0] == "closed"
    state, reasons = evaluate()
    assert state == "open"
    assert {"cpu-saturated", "requests-high:cpu", "filesystem-low:/"} <= set(reasons)
    disk["available"] = 32*gib
    assert evaluate(False)[0] == "open"
    assert evaluate()[0] == "closed"
    disk["available"] = 25*gib
    assert evaluate(False)[0] == "closed"
    disk["available"] = 43*gib
    sample["memoryAvailable"] = 200*1024**2
    assert evaluate()[0] == "closed"
    sample["memoryAvailable"] = 2*gib
    node["status"]["conditions"].append({"type": "DiskPressure", "status": "True"})
    assert evaluate()[0] == "closed"
    assert controller.capacity_window(node, {}, migration=True)[0] == "unknown"
