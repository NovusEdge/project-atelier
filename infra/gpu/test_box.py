import importlib.util
import pathlib
from types import SimpleNamespace

import pytest

HERE = pathlib.Path(__file__).parent
_spec = importlib.util.spec_from_file_location("box", HERE / "box.py")
box = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(box)


def instance(name, id_, location="FIN-02"):
    return SimpleNamespace(id=id_, hostname=name, status="running", ip="10.0.0.9", instance_type="1H100.80S.30V",
                           location=location, os_volume_id=f"os-{id_}")


class Account:
    """The parts of a Verda client box.py uses: one cache volume, one admin key, some instances."""

    def __init__(self, stock=(), instances=(), volume_attached_to=None):
        self.created, self.deleted = [], []
        self.listed = list(instances)
        volume = SimpleNamespace(id="vol-1", name="atelier-gpu-cache", location="FIN-02", size=150,
                                 instance_id=volume_attached_to, target=None)
        self.volumes = SimpleNamespace(get=lambda: [volume])
        self.ssh_keys = SimpleNamespace(get=lambda: [SimpleNamespace(id="key-1", name="atelier-gpu-admin")])
        self.instances = SimpleNamespace(
            get=lambda: list(self.listed),
            get_by_id=lambda id_: next(i for i in self.listed if i.id == id_),
            is_available=lambda t, is_spot=False, location_code=None: (t, location_code) in set(stock),
            create=self._create,
            action=self._action,
        )

    def _create(self, **kw):
        self.created.append(kw)
        made = SimpleNamespace(id="i-new", hostname=kw["hostname"], status="running", ip="10.0.0.7",
                               instance_type=kw["instance_type"], location=kw["location"], os_volume_id="os-new")
        self.listed.append(made)
        return made

    def _action(self, id_list, action, volume_ids=None, delete_permanently=False):
        self.deleted.append((id_list, action, volume_ids, delete_permanently))


def test_up_finds_its_instance_or_creates_one_beside_the_cache_volume():
    account = Account(stock=[("1H200.141S.44V", "FIN-02")])
    got = box.up(account, "atelier-gpu-7")
    (made,) = account.created
    assert (made["instance_type"], made["location"], made["hostname"]) == ("1H200.141S.44V", "FIN-02", "atelier-gpu-7")
    assert made["existing_volumes"] == ["vol-1"] and made["ssh_key_ids"] == ["key-1"]
    assert got == {"id": "i-new", "host": "10.0.0.7", "type": "1H200.141S.44V", "location": "FIN-02"}
    assert box.up(account, "atelier-gpu-7")["id"] == "i-new" and len(account.created) == 1
    for waiting in (Account(), Account(stock=[("1H100.80S.30V", "FIN-02")], volume_attached_to="i-old")):
        with pytest.raises(SystemExit) as stopped:
            box.up(waiting, "atelier-gpu-8")
        assert stopped.value.code == box.NO_STOCK and not waiting.created


def test_down_deletes_only_its_name_and_keeps_the_cache_volume():
    account = Account(instances=[instance("atelier-gpu-4", "i-4"), instance("research-run", "i-r"),
                                 instance("atelier-gpu-5", "i-5")])
    assert box.down(account, "atelier-gpu-4") == ["i-4"]
    assert account.deleted == [("i-4", "delete", ["os-i-4"], True)]
    for name in ("research-run", "atelier-gpu-"):
        with pytest.raises(SystemExit):
            box.down(account, name)
    assert len(account.deleted) == 1
