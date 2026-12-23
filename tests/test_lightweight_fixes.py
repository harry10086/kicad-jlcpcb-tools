"""Unit tests for lightweight upstream fixes and SZLCSC API parsing."""

from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock

# Ensure repo root is importable
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_package_module(module_name: str, stubs: dict[str, ModuleType]):
    """Import a top-level repo module inside a fake package namespace."""
    import importlib

    saved = {}
    for name, mod in stubs.items():
        saved[name] = sys.modules.get(name)
        sys.modules[name] = mod
    try:
        pkg_name = "_kicad_jlcpcb_test_pkg"
        if pkg_name not in sys.modules:
            pkg = ModuleType(pkg_name)
            pkg.__path__ = [str(ROOT)]
            sys.modules[pkg_name] = pkg
        full = f"{pkg_name}.{module_name}"
        if full in sys.modules:
            del sys.modules[full]
        return importlib.import_module(full)
    finally:
        for name, orig in saved.items():
            if orig is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = orig


def _make_wx_stub():
    wx_mod = ModuleType("wx")
    dv_mod = ModuleType("wx.dataview")
    dv_mod.PyDataViewModel = object
    dv_mod.NullDataViewItem = None
    dv_mod.DataViewIconText = lambda text, icon: (text, icon)
    wx_mod.dataview = dv_mod
    wx_mod.Bitmap = MagicMock()
    wx_mod.Icon = MagicMock()
    wx_mod.BitmapBundle = MagicMock()
    wx_mod.SystemSettings = MagicMock()
    wx_mod.PlatformInformation = MagicMock()
    return {"wx": wx_mod, "wx.dataview": dv_mod}


def _make_pcbnew_stub():
    pcb = ModuleType("pcbnew")
    for name in [
        "EXCELLON_WRITER",
        "PCB_PLOT_PARAMS",
        "PCB_VIA",
        "PLOT_CONTROLLER",
        "PLOT_FORMAT_GERBER",
        "VECTOR2I",
        "ZONE_FILLER",
        "B_Cu",
        "B_Mask",
        "B_Paste",
        "B_SilkS",
        "Edge_Cuts",
        "F_Cu",
        "F_Mask",
        "F_Paste",
        "F_SilkS",
        "DRILL_MARKS_NO_DRILL_SHAPE",
        "Refresh",
        "wxPoint",
    ]:
        setattr(pcb, name, MagicMock())
    pcb.F_Fab = 48
    pcb.B_Fab = 49
    pcb.B_Cu = 31
    pcb.F_Cu = 0
    pcb.PAD_ATTRIB_NPTH = 3
    pcb.FromMM = lambda v: v
    pcb.ToMM = lambda v: v
    return {"pcbnew": pcb}


def test_extract_szlcsc_datasheet_filetype_vo_list():
    import lcsc_api

    vo = {
        "pdfUrl": "",
        "fileTypeVOList": [
            {
                "fileType": "certification_data_property",
                "detailVOList": [{"fileUrl": "/upload/public/cert.pdf"}],
            },
            {
                "fileType": "pdf_property",
                "detailVOList": [
                    {
                        "fileName": "wj01897",
                        "fileUrl": "/upload/public/pdf/source/20200306/test.pdf",
                    }
                ],
            },
        ],
    }
    assert (
        lcsc_api.extract_szlcsc_datasheet(vo)
        == "https://atta.szlcsc.com/upload/public/pdf/source/20200306/test.pdf"
    )


def test_extract_szlcsc_datasheet_prefers_pdf_url():
    import lcsc_api

    vo = {
        "pdfUrl": "https://example.com/direct.pdf",
        "fileTypeVOList": [
            {"fileType": "pdf_property", "detailVOList": [{"fileUrl": "/ignored.pdf"}]}
        ],
    }
    assert lcsc_api.extract_szlcsc_datasheet(vo) == "https://example.com/direct.pdf"


def test_is_bitmap_and_pdf():
    import lcsc_api

    assert lcsc_api._is_bitmap(b"\x89PNG\r\n\x1a\nrest")
    assert lcsc_api._is_bitmap(b"\xff\xd8\xff\xe0rest")
    assert lcsc_api._is_bitmap(b"RIFF\x00\x00\x00\x00WEBP")
    assert not lcsc_api._is_bitmap(b"<html>error</html>")
    assert lcsc_api._is_pdf(b"%PDF-1.7\n")
    assert not lcsc_api._is_pdf(b"<!DOCTYPE html>")


def test_helpers_fixes():
    stubs = {**_make_wx_stub(), **_make_pcbnew_stub()}
    helpers = _load_package_module("helpers", stubs)

    # get_valid_footprints no longer drops refs >= 8 chars (#718)
    fps = [
        SimpleNamespace(GetReference=lambda: "R1"),
        SimpleNamespace(GetReference=lambda: "CONN_USB_MAIN_1"),
        SimpleNamespace(GetReference=lambda: ""),
    ]
    board = SimpleNamespace(GetFootprints=lambda: fps)
    valid = [fp.GetReference() for fp in helpers.get_valid_footprints(board)]
    assert valid == ["R1", "CONN_USB_MAIN_1"]

    # set_lcsc_value handles None safely
    helpers.set_lcsc_value(None, "C25804")

    # set_lcsc_value works without GetFieldByName (#711) and hides on F.Fab/B.Fab
    target_field = SimpleNamespace(
        GetName=lambda: "LCSC",
        GetText=lambda: "C12345",
        visible=True,
        layer=None,
    )
    target_field.SetVisible = lambda v: setattr(target_field, "visible", v)
    target_field.SetLayer = lambda layer: setattr(target_field, "layer", layer)

    fp_no_lookup = SimpleNamespace(
        GetFields=lambda: [target_field],
        SetField=lambda name, val: None,
        GetLayer=lambda: 31,  # B_Cu
    )
    stubs["pcbnew"].B_Fab = 49
    with MagicMock():
        sys.modules["pcbnew"] = stubs["pcbnew"]
        try:
            helpers.set_lcsc_value(fp_no_lookup, "C25804")
        finally:
            sys.modules.pop("pcbnew", None)
    assert target_field.visible is False
    assert target_field.layer == 49

    # iter_board_items supports indexable containers lacking iterator (#827)
    class IndexOnly:
        def __init__(self, items):
            self._items = items

        def __len__(self):
            return len(self._items)

        def __getitem__(self, idx):
            return self._items[idx]

        def __iter__(self):
            raise AttributeError("SwigPyIterator has no attribute next")

    raw = [SimpleNamespace(Cast=lambda: "casted_0"), "plain_1"]
    assert list(helpers.iter_board_items(IndexOnly(raw))) == ["casted_0", "plain_1"]

    # get_is_dnp
    assert helpers.get_is_dnp(SimpleNamespace(IsDNP=lambda: True)) is True
    assert helpers.get_is_dnp(SimpleNamespace(IsDNP=lambda: False)) is False
    assert helpers.get_is_dnp(SimpleNamespace()) is False
    assert helpers.get_is_dnp(None) is False


def test_split_bom_designators():
    stubs = {**_make_wx_stub(), **_make_pcbnew_stub()}
    fab = _load_package_module("fabrication", stubs)

    assert fab.split_bom_designators([]) == []
    assert fab.split_bom_designators(["R1", "R2", "R3"], max_len=10) == [["R1", "R2", "R3"]]
    chunks = fab.split_bom_designators(["R100", "R101", "R102", "R103"], max_len=10)
    assert chunks == [["R100", "R101"], ["R102", "R103"]]
    for chunk in chunks:
        assert len(",".join(chunk)) <= 10


def test_datamodel_price_sort():
    stubs = {**_make_wx_stub(), **_make_pcbnew_stub()}
    dm = _load_package_module("datamodel", stubs)

    values = [
        "价格数据错误",
        "10 个元件: 单价 ¥10.5 / 合计 ¥105.0",
        "10 个元件: 单价 ¥0.008 / 合计 ¥0.08",
        "10 个元件: 单价 ¥1.2 / 合计 ¥12.0",
        "10 个元件: 单价 ¥0.1 / 合计 ¥1.0",
        "",
    ]
    sorted_asc = sorted(values, key=lambda v: dm.price_sort_key(v, ascending=True))
    assert sorted_asc[:4] == [
        "10 个元件: 单价 ¥0.008 / 合计 ¥0.08",
        "10 个元件: 单价 ¥0.1 / 合计 ¥1.0",
        "10 个元件: 单价 ¥1.2 / 合计 ¥12.0",
        "10 个元件: 单价 ¥10.5 / 合计 ¥105.0",
    ]
    sorted_desc = sorted(values, key=lambda v: dm.price_sort_key(v, ascending=False))
    assert sorted_desc[:4] == [
        "10 个元件: 单价 ¥10.5 / 合计 ¥105.0",
        "10 个元件: 单价 ¥1.2 / 合计 ¥12.0",
        "10 个元件: 单价 ¥0.1 / 合计 ¥1.0",
        "10 个元件: 单价 ¥0.008 / 合计 ¥0.08",
    ]
    assert sorted_desc[4:] == ["", "价格数据错误"]


def test_extract_szlcsc_cache_fields():
    import lcsc_api

    vo_basic = {
        "stockNumber": 12345,
        "smtLabel": "SMT基础库",
        "productName": "厚膜电阻 10kΩ",
    }
    assert lcsc_api.extract_szlcsc_cache_fields(vo_basic) == {
        "stock": 12345,
        "type": "Basic",
        "description": "厚膜电阻 10kΩ",
    }

    vo_ext = {
        "stockNumber": 50,
        "smtLabel": "SMT扩展库",
        "productName": "LDO 3.3V",
    }
    assert lcsc_api.extract_szlcsc_cache_fields(vo_ext) == {
        "stock": 50,
        "type": "Extended",
        "description": "LDO 3.3V",
    }

    assert lcsc_api.extract_szlcsc_cache_fields(None) == {
        "stock": 0,
        "type": "",
        "description": "",
    }


def test_parse_lceda_stock():
    import lcsc_api

    assert lcsc_api._parse_lceda_stock({"stockNumber": "39906", "splitRatio": 10}) == 399060
    assert lcsc_api._parse_lceda_stock({"stockNumber": "43686", "splitRatio": 100}) == 4368600
    assert lcsc_api._parse_lceda_stock({"stockNumber": "26253", "splitRatio": 1}) == 26253
    assert lcsc_api._parse_lceda_stock({"stockNumber": "100", "splitRatio": None}) == 100
    assert lcsc_api._parse_lceda_stock({"stockNumber": "bad"}) == 0


def test_get_part_data_szlcsc_requires_exact_match(monkeypatch):
    import lcsc_api

    def fake_post(url, **kwargs):
        resp = MagicMock()
        resp.status_code = 200
        if "pro.lceda.cn" in url:
            codes = kwargs["json"]["codes"]
            result = []
            if "C25804" in codes:
                result.append(
                    {
                        "attributes": {
                            "Supplier Part": "C25804",
                            "JLCPCB Part Class": "Basic Part",
                            "LCSC Part Name": "厚膜电阻 10kΩ",
                            "Manufacturer Part": "0603WAF1002T5E",
                        }
                    }
                )
            resp.json.return_value = {"result": result}
        else:
            resp.json.return_value = {
                "code": 200,
                "ok": True,
                "result": {
                    "total": 2,
                    "productList": [
                        {"code": "C99999", "stockNumber": "1", "splitRatio": 1},
                        {"code": "C25804", "stockNumber": "43686", "splitRatio": 100, "name": "厚膜电阻 10kΩ"},
                    ],
                },
            }
        return resp

    monkeypatch.setattr(lcsc_api.requests, "post", fake_post)

    api = lcsc_api.LCSC_API()
    hit = api.get_part_data_szlcsc("c25804")
    assert hit["success"] is True
    vo = hit["data"]["productVO"]
    assert vo["productCode"] == "C25804"
    assert vo["stockNumber"] == 4368600
    assert vo["smtLabel"] == "SMT基础库"

    miss = api.get_part_data_szlcsc("C12345678")
    assert miss["success"] is False
    assert "No exact match" in miss["msg"]


def test_library_online_only(tmp_path):
    stubs = {**_make_wx_stub(), **_make_pcbnew_stub()}
    library_mod = _load_package_module("library", stubs)

    fake_store = SimpleNamespace(
        get_part_details_cache=lambda num: (
            {"stock": 100, "type": "Basic", "description": "10k"}
            if num == "C25804"
            else None
        )
    )
    fake_parent = SimpleNamespace(project_path=str(tmp_path), store=fake_store)
    lib = library_mod.Library(fake_parent)

    assert not hasattr(lib, "partsdb_file")
    assert not hasattr(lib, "download")
    assert lib.get_part_details("C25804")["type"] == "Basic"
    assert lib.get_part_details("C25804")["stock"] == 100
    assert lib.get_part_details("C00000")["stock"] == ""

