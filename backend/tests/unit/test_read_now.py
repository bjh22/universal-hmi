"""One read per button press (plan step 5): TagEngine.read_now()."""

from app.models.tag import Tag, TagDataType
from app.services.tag_engine import TagEngine


class DirectDriver:
    """Like the OPC UA driver: values pushed, plus read_tags_direct() for a press."""

    def __init__(self, values, connected=True, fail=False):
        self.values = values
        self.connected = connected
        self.fail = fail
        self.calls = []

    async def read_tags_direct(self, addresses):
        self.calls.append(list(addresses))
        if self.fail:
            raise TimeoutError("no answer")
        return {a: self.values.get(a) for a in addresses}


class PolledDriver:
    connected = True


class Manager:
    def __init__(self, drivers):
        self.drivers = drivers

    def get_driver(self, ds_id):
        return self.drivers.get(ds_id)


def _tag(name, tag_id, ds, address):
    return Tag(id=tag_id, name=name, data_type=TagDataType.FLOAT, data_source_id=ds,
               address=address, simulation_enabled=False, is_system=False)


def _engine(drivers):
    te = TagEngine()
    te.register_tag(_tag("A", 1, 1, "ns=2;s=A"))
    te.register_tag(_tag("A2", 2, 1, "ns=2;s=A"))  # same address
    te.register_tag(_tag("B", 3, 1, "ns=2;s=B"))
    te.register_tag(_tag("C", 4, 1, "ns=2;s=C"))
    te.register_tag(_tag("M", 5, 2, "40001"))
    te.set_driver_manager(Manager(drivers))
    te.ingest(1, [("ns=2;s=A", 1.0, "good"), ("ns=2;s=B", 2.0, "good")])
    te.ingest(2, [("40001", 9.0, "good")])
    return te


async def test_device_tags_are_read_once_per_press():
    direct = DirectDriver({"ns=2;s=A": 10.0, "ns=2;s=B": 20.0})
    te = _engine({1: direct, 2: PolledDriver()})
    result = await te.read_now(["A", "A2", "B", "M", "Nope"])
    assert direct.calls == [["ns=2;s=A", "ns=2;s=B"]]  # one read, just these tags
    assert {n: (tv.value, tv.quality) for n, tv in result.items()} == {
        "A": (10.0, "good"), "A2": (10.0, "good"), "B": (20.0, "good"), "M": (9.0, "good"),
    }
    # The live table still follows the subscription
    assert te.get_value("A").value == 1.0


async def test_unreadable_tags_come_back_bad():
    te = _engine({1: DirectDriver({"ns=2;s=A": 10.0}), 2: PolledDriver()})
    result = await te.read_now(["A", "C"])
    assert (result["C"].value, result["C"].quality) == (None, "bad")

    for driver in (DirectDriver({}, connected=False), DirectDriver({}, fail=True)):
        te = _engine({1: driver, 2: PolledDriver()})
        result = await te.read_now(["A"])
        assert (result["A"].value, result["A"].quality) == (None, "bad")
