"""Contains the main window of the plugin."""

from contextlib import suppress
import json
import logging
import os
import re
import sys
from threading import Thread
import time

import pcbnew as kicad_pcbnew
import wx  # pylint: disable=import-error
from wx import adv  # pylint: disable=import-error
import wx.dataview as dv  # pylint: disable=import-error

from .corrections import CorrectionManagerDialog
from .datamodel import PartListDataModel
from .derive_params import params_for_part
from .events import (
    EVT_ASSIGN_PARTS_EVENT,
    EVT_LOGBOX_APPEND_EVENT,
    EVT_MESSAGE_EVENT,
    EVT_POPULATE_FOOTPRINT_LIST_EVENT,
    EVT_UPDATE_SETTING,
    LogboxAppendEvent,
)
from .fabrication import Fabrication
from .helpers import (
    PLUGIN_PATH,
    GetScaleFactor,
    HighResWxSize,
    getVersion,
    iter_board_items,
    loadBitmapScaled,
    set_lcsc_value,
    toggle_exclude_from_bom,
    toggle_exclude_from_pos,
)
from .lcsc_api import LCSC_API, _parse_lceda_stock
from .library import Library
from .partdetails import PartDetailsDialog
from .partmapper import PartMapperManagerDialog
from .partselector import PartSelectorDialog
from .schematicexport import SchematicExport
from .settings import SettingsDialog
from .store import Store

logging.getLogger("requests").setLevel(logging.WARNING)
logging.getLogger("urllib3").setLevel(logging.WARNING)

ID_GENERATE = 1000
ID_LAYERS = 1001
ID_CORRECTIONS = 1002
ID_MAPPINGS = 1003
ID_REFRESH_LCSC = 1004
ID_SETTINGS = 1005
ID_SELECT_PART = 1006
ID_REMOVE_LCSC_NUMBER = 1007
ID_SELECT_ALIKE = 1008
ID_TOGGLE_BOM_POS = 1009
ID_TOGGLE_BOM = 1010
ID_TOGGLE_POS = 1011
ID_PART_DETAILS = 1012
ID_HIDE_BOM = 1013
ID_HIDE_POS = 1014
ID_SAVE_MAPPINGS = 1015
ID_EXPORT_TO_SCHEMATIC = 1016
ID_CONTEXT_MENU_COPY_LCSC = wx.NewIdRef()
ID_CONTEXT_MENU_PASTE_LCSC = wx.NewIdRef()
ID_CONTEXT_MENU_ADD_ROT_BY_REFERENCE = wx.NewIdRef()
ID_CONTEXT_MENU_ADD_ROT_BY_PACKAGE = wx.NewIdRef()
ID_CONTEXT_MENU_ADD_ROT_BY_NAME = wx.NewIdRef()
ID_CONTEXT_MENU_FIND_MAPPING = wx.NewIdRef()
ID_CONTEXT_MENU_ADD_MAPPING = wx.NewIdRef()


class KicadProvider:
    """KiCad implementation of the provider, see standalone_impl.py for the stub version."""

    def get_pcbnew(self):
        """Get the pcbnew instance."""
        return kicad_pcbnew


class JLCPCBTools(wx.Dialog):
    """JLCPCBTools main dialog."""

    def __init__(self, parent, kicad_provider=KicadProvider()):
        while not wx.GetApp():
            time.sleep(1)
        wx.Dialog.__init__(
            self,
            parent,
            id=wx.ID_ANY,
            title=f"JLCPCB 工具 [ {getVersion()} ]",
            pos=wx.DefaultPosition,
            size=wx.Size(1500, 900),
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER | wx.MAXIMIZE_BOX,
        )
        self.pcbnew = kicad_provider.get_pcbnew()
        self.window = wx.GetTopLevelParent(self)
        self.SetSize(HighResWxSize(self.window, wx.Size(1500, 900)))
        self.scale_factor = GetScaleFactor(self.window)
        self.project_path = os.path.split(self.pcbnew.GetBoard().GetFileName())[0]
        self.board_name = os.path.split(self.pcbnew.GetBoard().GetFileName())[1]
        self.schematic_name = f"{self.board_name.split('.')[0]}.kicad_sch"
        self.hide_bom_parts = False
        self.hide_pos_parts = False
        self._refreshing_lcsc = False
        self._closing = False
        self.library: Library
        self.store: Store
        self.settings = {}
        self.load_settings()
        self.Bind(wx.EVT_CLOSE, self.quit_dialog)

        # ---------------------------------------------------------------------
        # ---------------------------- Hotkeys --------------------------------
        # ---------------------------------------------------------------------
        quitid = wx.NewId()
        self.Bind(wx.EVT_MENU, self.quit_dialog, id=quitid)

        entries = [wx.AcceleratorEntry(), wx.AcceleratorEntry(), wx.AcceleratorEntry()]
        entries[0].Set(wx.ACCEL_CTRL, ord("W"), quitid)
        entries[1].Set(wx.ACCEL_CTRL, ord("Q"), quitid)
        entries[2].Set(wx.ACCEL_SHIFT, wx.WXK_ESCAPE, quitid)
        accel = wx.AcceleratorTable(entries)
        self.SetAcceleratorTable(accel)

        # ---------------------------------------------------------------------
        # -------------------- Horizontal top buttons -------------------------
        # ---------------------------------------------------------------------

        self.upper_toolbar = wx.ToolBar(
            self,
            wx.ID_ANY,
            wx.DefaultPosition,
            wx.Size(1500, -1),
            wx.TB_HORIZONTAL | wx.TB_TEXT | wx.TB_NODIVIDER,
        )

        self.generate_button = self.upper_toolbar.AddTool(
            ID_GENERATE,
            "生成",
            loadBitmapScaled("fabrication.png", self.scale_factor),
            "生成 JLCPCB 生产文件",
        )

        self.upper_toolbar.AddSeparator()

        self.layer_selection = adv.BitmapComboBox(
            self.upper_toolbar, ID_LAYERS, style=wx.CB_READONLY
        )

        layer_options = [
            "自动",
            "1 层",
            "2 层",
            "4 层",
            "6 层",
            "8 层",
            "10 层",
            "12 层",
            "14 层",
            "16 层",
            "18 层",
            "20 层",
        ]

        for option in layer_options:
            self.layer_selection.Append(
                option,
                loadBitmapScaled(
                    "mdi-layers-triple-outline.png", self.scale_factor, True
                ),
            )

        self.layer_selection.SetSelection(0)

        self.upper_toolbar.AddControl(self.layer_selection)

        self.upper_toolbar.AddStretchableSpace()

        self.refresh_button = self.upper_toolbar.AddTool(
            ID_REFRESH_LCSC,
            "刷新元件信息",
            loadBitmapScaled("mdi-cloud-download-outline.png", self.scale_factor),
            "从立创商城刷新所选元件（未选择时刷新全部）的库存、类型与描述",
        )

        self.correction_button = self.upper_toolbar.AddTool(
            ID_CORRECTIONS,
            "修正",
            loadBitmapScaled("mdi-format-rotate-90.png", self.scale_factor),
            "管理元件修正",
        )

        self.mapping_button = self.upper_toolbar.AddTool(
            ID_MAPPINGS,
            "映射",
            loadBitmapScaled("mdi-selection.png", self.scale_factor),
            "管理元件映射",
        )

        self.upper_toolbar.AddSeparator()

        self.settings_button = self.upper_toolbar.AddTool(
            ID_SETTINGS,
            "设置",
            loadBitmapScaled("mdi-cog-outline.png", self.scale_factor),
            "管理设置",
        )

        self.upper_toolbar.Realize()

        self.Bind(wx.EVT_TOOL, self.generate_fabrication_data, self.generate_button)
        self.Bind(wx.EVT_TOOL, self.refresh_lcsc_info, self.refresh_button)
        self.Bind(wx.EVT_TOOL, self.manage_corrections, self.correction_button)
        self.Bind(wx.EVT_TOOL, self.manage_mappings, self.mapping_button)
        self.Bind(wx.EVT_TOOL, self.manage_settings, self.settings_button)

        # ---------------------------------------------------------------------
        # ------------------ Right side toolbar List --------------------------
        # ---------------------------------------------------------------------

        self.right_toolbar = wx.ToolBar(
            self,
            wx.ID_ANY,
            wx.DefaultPosition,
            wx.Size(int(self.scale_factor * 160), -1),
            wx.TB_VERTICAL | wx.TB_TEXT | wx.TB_NODIVIDER,
        )

        self.select_part_button = self.right_toolbar.AddTool(
            ID_SELECT_PART,
            "分配 LCSC 编号",
            loadBitmapScaled(
                "mdi-database-search-outline.png",
                self.scale_factor,
            ),
            "为封装分配 LCSC 编号",
        )

        self.remove_lcsc_number_button = self.right_toolbar.AddTool(
            ID_REMOVE_LCSC_NUMBER,
            "移除 LCSC 编号",
            loadBitmapScaled(
                "mdi-close-box-outline.png",
                self.scale_factor,
            ),
            "从封装移除 LCSC 编号",
        )

        self.select_alike_button = self.right_toolbar.AddTool(
            ID_SELECT_ALIKE,
            "选择相同元件",
            loadBitmapScaled(
                "mdi-checkbox-multiple-marked.png",
                self.scale_factor,
            ),
            "选择相同的封装",
        )

        self.toggle_bom_pos_button = self.right_toolbar.AddTool(
            ID_TOGGLE_BOM_POS,
            "切换 BOM 和 POS",
            loadBitmapScaled(
                "bom-pos.png",
                self.scale_factor,
            ),
            "切换排除 BOM 和 POS 属性",
        )

        self.toggle_bom_button = self.right_toolbar.AddTool(
            ID_TOGGLE_BOM,
            "切换 BOM",
            loadBitmapScaled(
                "mdi-format-list-bulleted.png",
                self.scale_factor,
            ),
            "切换排除 BOM 属性",
        )

        self.toggle_pos_button = self.right_toolbar.AddTool(
            ID_TOGGLE_POS,
            "切换 POS",
            loadBitmapScaled(
                "mdi-crosshairs-gps.png",
                self.scale_factor,
            ),
            "切换排除 POS 属性",
        )

        self.part_details_button = self.right_toolbar.AddTool(
            ID_PART_DETAILS,
            "元件详情",
            loadBitmapScaled(
                "mdi-text-box-search-outline.png",
                self.scale_factor,
            ),
            "显示已分配 LCSC 元件的详情",
        )

        self.hide_bom_button = self.right_toolbar.AddCheckTool(
            ID_HIDE_BOM,
            "隐藏已排除的 BOM",
            loadBitmapScaled(
                "mdi-eye-off-outline.png",
                self.scale_factor,
            ),
            wx.NullBitmap,
            "隐藏已排除的 BOM 元件",
        )

        self.hide_pos_button = self.right_toolbar.AddCheckTool(
            ID_HIDE_POS,
            "隐藏已排除的 POS",
            loadBitmapScaled(
                "mdi-eye-off-outline.png",
                self.scale_factor,
            ),
            wx.NullBitmap,
            "隐藏已排除的 POS 元件",
        )

        self.save_all_button = self.right_toolbar.AddTool(
            ID_SAVE_MAPPINGS,
            "保存映射",
            loadBitmapScaled(
                "mdi-content-save-settings.png",
                self.scale_factor,
            ),
            "保存全部映射",
        )

        self.export_schematic_button = self.right_toolbar.AddTool(
            ID_EXPORT_TO_SCHEMATIC,
            "导出到原理图",
            loadBitmapScaled(
                "mdi-application-export.png",
                self.scale_factor,
            ),
            "将映射导出到原理图",
        )

        self.Bind(wx.EVT_TOOL, self.select_part, self.select_part_button)
        self.Bind(wx.EVT_TOOL, self.remove_lcsc_number, self.remove_lcsc_number_button)
        self.Bind(wx.EVT_TOOL, self.select_alike, self.select_alike_button)
        self.Bind(wx.EVT_TOOL, self.toggle_bom_pos, self.toggle_bom_pos_button)
        self.Bind(wx.EVT_TOOL, self.toggle_bom, self.toggle_bom_button)
        self.Bind(wx.EVT_TOOL, self.toggle_pos, self.toggle_pos_button)
        self.Bind(wx.EVT_TOOL, self.get_part_details, self.part_details_button)
        self.Bind(wx.EVT_TOOL, self.OnBomHide, self.hide_bom_button)
        self.Bind(wx.EVT_TOOL, self.OnPosHide, self.hide_pos_button)
        self.Bind(wx.EVT_TOOL, self.save_all_mappings, self.save_all_button)
        self.Bind(wx.EVT_TOOL, self.export_to_schematic, self.export_schematic_button)

        self.right_toolbar.Realize()

        # ---------------------------------------------------------------------
        # ----------------------- Footprint List ------------------------------
        # ---------------------------------------------------------------------

        table_sizer = wx.BoxSizer(wx.HORIZONTAL)
        table_sizer.SetMinSize(HighResWxSize(self.window, wx.Size(-1, 600)))

        table_scroller = wx.ScrolledWindow(self, style=wx.HSCROLL | wx.VSCROLL)
        table_scroller.SetScrollRate(20, 20)

        self.footprint_list = dv.DataViewCtrl(
            table_scroller,
            style=wx.BORDER_THEME | dv.DV_ROW_LINES | dv.DV_VERT_RULES | dv.DV_MULTIPLE,
        )

        reference = self.footprint_list.AppendTextColumn(
            "Ref", 0, width=50, mode=dv.DATAVIEW_CELL_INERT, align=wx.ALIGN_CENTER
        )
        value = self.footprint_list.AppendTextColumn(
            "Value (Name)",
            1,
            width=150,
            mode=dv.DATAVIEW_CELL_INERT,
            align=wx.ALIGN_CENTER,
        )
        footprint = self.footprint_list.AppendTextColumn(
            "Footprint",
            2,
            width=250,
            mode=dv.DATAVIEW_CELL_INERT,
            align=wx.ALIGN_CENTER,
        )
        params = self.footprint_list.AppendTextColumn(
            "LCSC Params",
            10,
            width=150,
            mode=dv.DATAVIEW_CELL_INERT,
            align=wx.ALIGN_CENTER,
        )
        lcsc = self.footprint_list.AppendTextColumn(
            "LCSC", 3, width=100, mode=dv.DATAVIEW_CELL_INERT, align=wx.ALIGN_CENTER
        )
        type = self.footprint_list.AppendTextColumn(
            "Type", 4, width=100, mode=dv.DATAVIEW_CELL_INERT, align=wx.ALIGN_CENTER
        )
        stock = self.footprint_list.AppendTextColumn(
            "Stock", 5, width=100, mode=dv.DATAVIEW_CELL_INERT, align=wx.ALIGN_CENTER
        )
        bom = self.footprint_list.AppendIconTextColumn(
            "BOM", 6, width=50, mode=dv.DATAVIEW_CELL_INERT
        )
        pos = self.footprint_list.AppendIconTextColumn(
            "POS", 7, width=50, mode=dv.DATAVIEW_CELL_INERT
        )
        correction = self.footprint_list.AppendTextColumn(
            "Correction",
            8,
            width=120,
            mode=dv.DATAVIEW_CELL_INERT,
            align=wx.ALIGN_CENTER,
        )
        side = self.footprint_list.AppendIconTextColumn(
            "Side", 9, width=50, mode=dv.DATAVIEW_CELL_INERT
        )

        reference.SetSortable(True)
        value.SetSortable(True)
        footprint.SetSortable(True)
        lcsc.SetSortable(True)
        type.SetSortable(True)
        stock.SetSortable(True)
        bom.SetSortable(True)
        pos.SetSortable(False)
        correction.SetSortable(True)
        side.SetSortable(True)
        params.SetSortable(True)

        scrolled_sizer = wx.BoxSizer(wx.VERTICAL)
        scrolled_sizer.Add(self.footprint_list, 1, wx.EXPAND)
        table_scroller.SetSizer(scrolled_sizer)

        table_sizer.Add(table_scroller, 20, wx.ALL | wx.EXPAND, 5)

        self.footprint_list.Bind(
            dv.EVT_DATAVIEW_SELECTION_CHANGED, self.OnFootprintSelected
        )

        self.footprint_list.Bind(dv.EVT_DATAVIEW_ITEM_ACTIVATED, self.select_part)

        self.footprint_list.Bind(dv.EVT_DATAVIEW_ITEM_CONTEXT_MENU, self.OnRightDown)

        table_sizer.Add(self.right_toolbar, 1, wx.EXPAND, 5)
        # ---------------------------------------------------------------------
        # --------------------- Bottom Logbox and Gauge -----------------------
        # ---------------------------------------------------------------------
        self.logbox = wx.TextCtrl(
            self,
            wx.ID_ANY,
            wx.EmptyString,
            wx.DefaultPosition,
            wx.DefaultSize,
            wx.TE_MULTILINE | wx.TE_READONLY,
        )
        self.logbox.SetMinSize(HighResWxSize(self.window, wx.Size(-1, 150)))
        self.gauge = wx.Gauge(
            self,
            wx.ID_ANY,
            100,
            wx.DefaultPosition,
            HighResWxSize(self.window, wx.Size(100, -1)),
            wx.GA_HORIZONTAL,
        )
        self.gauge.SetValue(0)
        self.gauge.SetMinSize(HighResWxSize(self.window, wx.Size(-1, 5)))

        # ---------------------------------------------------------------------
        # ---------------------- Main Layout Sizer ----------------------------
        # ---------------------------------------------------------------------

        self.SetSizeHints(HighResWxSize(self.window, wx.Size(1200, -1)), wx.DefaultSize)
        layout = wx.BoxSizer(wx.VERTICAL)
        layout.Add(self.upper_toolbar, 0, wx.ALL | wx.EXPAND, 5)
        layout.Add(table_sizer, 20, wx.ALL | wx.EXPAND, 5)
        layout.Add(self.logbox, 0, wx.ALL | wx.EXPAND, 5)
        layout.Add(self.gauge, 0, wx.ALL | wx.EXPAND, 5)

        self.SetSizer(layout)
        self.Layout()
        self.Centre(wx.BOTH)

        # ---------------------------------------------------------------------
        # ------------------------ Custom Events ------------------------------
        # ---------------------------------------------------------------------

        self.Bind(EVT_MESSAGE_EVENT, self.display_message)
        self.Bind(EVT_ASSIGN_PARTS_EVENT, self.assign_parts)
        self.Bind(EVT_POPULATE_FOOTPRINT_LIST_EVENT, self.populate_footprint_list)
        self.Bind(EVT_UPDATE_SETTING, self.update_settings)

        self.Bind(EVT_LOGBOX_APPEND_EVENT, self.logbox_append)

        self.enable_part_specific_toolbar_buttons(False)

        self.init_logger()
        self.partlist_data_model = PartListDataModel(self.scale_factor)
        self.footprint_list.AssociateModel(self.partlist_data_model)

        self.init_data()

    def init_data(self):
        """Initialize the library and populate the main window."""
        self.init_library()
        self.init_fabrication()
        self.init_store()
        self.library.create_mapping_table()

        self.logger.debug("kicad version: %s", kicad_pcbnew.GetBuildVersion())

    def quit_dialog(self, *_):
        """Destroy dialog on close."""
        self._closing = True
        self.logger.info("quit_dialog()")
        root = logging.getLogger()
        with suppress(AttributeError):
            root.removeHandler(self.logging_handler1)
        with suppress(AttributeError):
            root.removeHandler(self.logging_handler2)

        self.Destroy()
        self.EndModal(0)

    def init_library(self):
        """Initialize the parts library."""
        self.library = Library(self)
        self.SetTitle(f"JLCPCB 工具 [ {getVersion()} ]")
        self.logger.debug("JLCPCB version %s (SZLCSC online mode)", getVersion())

    def init_store(self):
        """Initialize the store of part assignments."""
        self.store = Store(self, self.project_path, self.pcbnew.GetBoard())
        self.populate_footprint_list()

    def init_fabrication(self):
        """Initialize the fabrication."""
        self.fabrication = Fabrication(self, self.pcbnew.GetBoard())

    def assign_parts(self, e):
        """Assign a selected LCSC number to parts."""
        self.logger.info(f"assign_parts [v3.9.1] lcsc={getattr(e, 'lcsc', 'None')}, refs={list(getattr(e, 'references', []))}")
        try:
            if getattr(e, "lcsc", ""):
                self.store.save_part_details_cache(
                    e.lcsc,
                    str(e.stock) if e.stock else "",
                    getattr(e, "type", ""),
                    getattr(e, "params", "")
                )
            stock_str = str(e.stock) if e.stock else ""
            for reference in e.references:
                self.logger.debug(f"assign_parts: processing ref={reference}, lcsc={e.lcsc}")
                self.store.set_lcsc(reference, e.lcsc)
                self.store.set_stock(reference, stock_str)
                board = self.pcbnew.GetBoard()
                fp = board.FindFootprintByReference(reference)
                if fp is None:
                    self.logger.warning(f"assign_parts: footprint {reference} not found on board")
                    continue

                # Write LCSC number to board footprint (wrapped in try/except to avoid breaking UI update)
                try:
                    set_lcsc_value(fp, e.lcsc)
                except Exception as ex:
                    self.logger.error(f"set_lcsc_value failed for {reference}: {ex}")

                params = getattr(e, "params", "")
                if not params:
                    params = params_for_part(self.library.get_part_details(e.lcsc))

                # Write LCSC Params field to board footprint (wrapped in try/except)
                if params and fp:
                    try:
                        fp.SetField("LCSC Params", params)

                        param_field = None
                        with suppress(Exception):
                            param_field = fp.GetFieldByName("LCSC Params")

                        if param_field is None:
                            with suppress(Exception):
                                for field in fp.GetFields():
                                    if field.GetName() == "LCSC Params":
                                        param_field = field
                                        break

                        fab_layer = kicad_pcbnew.B_Fab if fp.GetLayer() == kicad_pcbnew.B_Cu else kicad_pcbnew.F_Fab
                        if param_field is not None:
                            param_field.SetVisible(False)
                            param_field.SetLayer(fab_layer)
                        else:
                            with suppress(Exception):
                                for item in fp.GraphicalItems():
                                    if hasattr(item, "GetText") and item.GetText() == params:
                                        item.SetVisible(False)
                                        item.SetLayer(fab_layer)
                    except Exception as ex:
                        self.logger.error(f"SetField LCSC Params failed for {reference}: {ex}")

                self.partlist_data_model.set_lcsc(
                    reference, e.lcsc, getattr(e, "type", ""), stock_str, params
                )
        except Exception as ex:
            self.logger.error(f"assign_parts failed: {ex}")
        finally:
            # ALWAYS force a full UI refresh, even if an exception occurred above
            self.logger.debug("assign_parts: calling populate_footprint_list()")
            self.populate_footprint_list()

    def display_message(self, e):
        """Dispaly a message with the data from the event."""
        styles = {
            "info": wx.ICON_INFORMATION,
            "warning": wx.ICON_WARNING,
            "error": wx.ICON_ERROR,
        }
        wx.MessageBox(e.text, e.title, style=styles.get(e.style, wx.ICON_INFORMATION))

    def get_correction(self, part: dict, corrections: list) -> str:
        """Try to find correction data for a given part."""
        # First check if the part name matches
        for regex, rotation, offset in corrections:
            if re.search(regex, str(part["reference"])):
                return f"{str(rotation)}°, {str(offset[0])}/{str(offset[1])} (ref)"
        # Then try to match by value
        for regex, rotation, offset in corrections:
            if re.search(regex, str(part["value"])):
                return f"{str(rotation)}°, {str(offset[0])}/{str(offset[1])} (val)"
        # If there was no match for the part name or value, check if the package matches
        for regex, rotation, offset in corrections:
            if re.search(regex, str(part["footprint"])):
                return f"{str(rotation)}°, {str(offset[0])}/{str(offset[1])} (fpt)"
        return "0°, 0.0/0.0"

    def populate_footprint_list(self, *_):
        """Populate list of footprints."""
        if not self.store:
            self.init_store()
        self.partlist_data_model.RemoveAll()
        details = {}
        items_to_select = []
        corrections = self.library.get_all_correction_data()
        for part in self.store.read_all():
            fp = self.pcbnew.GetBoard().FindFootprintByReference(part["reference"])
            # Get part stock and type from library, skip if part number was already looked up before
            if part["lcsc"] and part["lcsc"] not in details:
                details[part["lcsc"]] = self.library.get_part_details(part["lcsc"])
            # don't show the part if hide BOM is set
            if self.hide_bom_parts and part["exclude_from_bom"]:
                continue
            # don't show the part if hide POS is set
            if self.hide_pos_parts and part["exclude_from_pos"]:
                continue
            item_data = [
                part["reference"],
                part["value"],
                part["footprint"],
                part["lcsc"],
                # Prefer type from cache
                str(details.get(part["lcsc"], {}).get("type", "") or ""),
                # Prefer stock from cache, fall back to native SQLite part_info storage; always str for DataViewCtrl
                str(details.get(part["lcsc"], {}).get("stock", "") or part.get("stock", "") or ""),
                part["exclude_from_bom"],
                part["exclude_from_pos"],
                str(self.get_correction(part, corrections)),
                str(fp.GetLayer()) if fp else "0",
                # Prefer raw description from cache; fall back to params_for_part for offline DB
                details.get(part["lcsc"], {}).get("description", "") or params_for_part(details.get(part["lcsc"], {})),
            ]
            self.partlist_data_model.AddEntry(item_data)
            if fp and fp.IsSelected():
                items_to_select.append(self.partlist_data_model.ObjectToItem(item_data))

        if items_to_select:
            def apply_selection():
                self.footprint_list.SetSelections(items_to_select)
                self.enable_part_specific_toolbar_buttons(True)
            wx.CallAfter(apply_selection)

    def OnBomHide(self, *_):
        """Hide all parts from the list that have 'in BOM' set to No."""
        self.hide_bom_parts = not self.hide_bom_parts
        if self.hide_bom_parts:
            self.hide_bom_button.SetNormalBitmap(
                loadBitmapScaled(
                    "",
                    self.scale_factor,
                )
            )
            self.hide_bom_button.SetNormalBitmap(
                loadBitmapScaled(
                    "mdi-eye-outline.png",
                    self.scale_factor,
                )
            )
            self.hide_bom_button.SetLabel("显示已排除的 BOM")
        else:
            self.hide_bom_button.SetNormalBitmap(
                loadBitmapScaled(
                    "",
                    self.scale_factor,
                )
            )
            self.hide_bom_button.SetNormalBitmap(
                loadBitmapScaled(
                    "mdi-eye-off-outline.png",
                    self.scale_factor,
                )
            )
            self.hide_bom_button.SetLabel("隐藏已排除的 BOM")
        self.populate_footprint_list()

    def OnPosHide(self, *_):
        """Hide all parts from the list that have 'in pos' set to No."""
        self.hide_pos_parts = not self.hide_pos_parts
        if self.hide_pos_parts:
            self.hide_pos_button.SetNormalBitmap(
                loadBitmapScaled(
                    "",
                    self.scale_factor,
                )
            )
            self.hide_pos_button.SetNormalBitmap(
                loadBitmapScaled(
                    "mdi-eye-outline.png",
                    self.scale_factor,
                )
            )
            self.hide_pos_button.SetLabel("显示已排除的 POS")
        else:
            self.hide_pos_button.SetNormalBitmap(
                loadBitmapScaled(
                    "",
                    self.scale_factor,
                )
            )
            self.hide_pos_button.SetNormalBitmap(
                loadBitmapScaled(
                    "mdi-eye-off-outline.png",
                    self.scale_factor,
                )
            )
            self.hide_pos_button.SetLabel("隐藏已排除的 POS")
        self.populate_footprint_list()

    def OnFootprintSelected(self, *_):
        """Enable the toolbar buttons when a selection was made."""
        self.enable_part_specific_toolbar_buttons(
            self.footprint_list.GetSelectedItemsCount() > 0
        )

        # clear the present selections
        selection = self.pcbnew.GetCurrentSelection()
        for selected in selection:
            selected.ClearSelected()

        # select all of the selected items in the footprint_list
        if self.footprint_list.GetSelectedItemsCount() > 0:
            for item in self.footprint_list.GetSelections():
                ref = self.partlist_data_model.get_reference(item)
                fp = self.pcbnew.GetBoard().FindFootprintByReference(ref)
                if fp is not None:
                    fp.SetSelected()
            # cause pcbnew to refresh the board with the changes to the selected footprint(s)
            self.pcbnew.Refresh()

    def enable_part_specific_toolbar_buttons(self, state):
        """Control the state of all the buttons that relate to parts in toolbar on the right side."""
        for button in (
            ID_SELECT_PART,
            ID_REMOVE_LCSC_NUMBER,
            ID_SELECT_ALIKE,
            ID_TOGGLE_BOM_POS,
            ID_TOGGLE_BOM,
            ID_TOGGLE_POS,
            ID_PART_DETAILS,
            ID_HIDE_BOM,
            ID_HIDE_POS,
        ):
            self.right_toolbar.EnableTool(button, state)

    def toggle_bom_pos(self, *_):
        """Toggle the exclude from BOM/POS attribute of a footprint."""
        for item in self.footprint_list.GetSelections():
            ref = self.partlist_data_model.get_reference(item)
            board = self.pcbnew.GetBoard()
            fp = board.FindFootprintByReference(ref)
            if fp is None:
                continue
            bom = toggle_exclude_from_bom(fp)
            pos = toggle_exclude_from_pos(fp)
            self.store.set_bom(ref, int(bom))
            self.store.set_pos(ref, int(pos))
            self.partlist_data_model.toggle_bom_pos(item)

    def toggle_bom(self, *_):
        """Toggle the exclude from BOM attribute of a footprint."""
        for item in self.footprint_list.GetSelections():
            ref = self.partlist_data_model.get_reference(item)
            board = self.pcbnew.GetBoard()
            fp = board.FindFootprintByReference(ref)
            if fp is None:
                continue
            bom = toggle_exclude_from_bom(fp)
            self.store.set_bom(ref, int(bom))
            self.partlist_data_model.toggle_bom(item)

    def toggle_pos(self, *_):
        """Toggle the exclude from POS attribute of a footprint."""
        for item in self.footprint_list.GetSelections():
            ref = self.partlist_data_model.get_reference(item)
            board = self.pcbnew.GetBoard()
            fp = board.FindFootprintByReference(ref)
            if fp is None:
                continue
            pos = toggle_exclude_from_pos(fp)
            self.store.set_pos(ref, int(pos))
            self.partlist_data_model.toggle_pos(item)

    def remove_lcsc_number(self, *_):
        """Remove an assigned a LCSC Part number to a footprint."""
        for item in self.footprint_list.GetSelections():
            ref = self.partlist_data_model.get_reference(item)
            self.store.set_lcsc(ref, "")
            self.store.set_stock(ref, "")
            board = self.pcbnew.GetBoard()
            fp = board.FindFootprintByReference(ref)
            try:
                set_lcsc_value(fp, "")
            except Exception as ex:
                self.logger.error(f"set_lcsc_value('') failed for {ref}: {ex}")
            self.partlist_data_model.remove_lcsc_number(item)
        self.populate_footprint_list()

    def select_alike(self, *_):
        """Select all parts that have the same value and footprint."""
        if self.footprint_list.GetSelectedItemsCount() > 1:
            self.logger.warning("请只选择一个元件。")
            return
        item = self.footprint_list.GetSelection()
        for item in self.partlist_data_model.select_alike(item):
            self.footprint_list.Select(item)

    def get_part_details(self, *_):
        """Fetch part details from LCSC and show them in a modal (one per unique LCSC number)."""
        seen = set()
        for item in self.footprint_list.GetSelections():
            if lcsc := self.partlist_data_model.get_lcsc(item):
                if lcsc not in seen:
                    seen.add(lcsc)
                    self.show_part_details_dialog(lcsc)

    def show_part_details_dialog(self, part):
        """Show the part details modal dialog."""
        wx.BeginBusyCursor()
        try:
            dialog = PartDetailsDialog(self, part)
            dialog.ShowModal()
        finally:
            wx.EndBusyCursor()
        self.populate_footprint_list()

    def refresh_lcsc_info(self, *_):
        """Fetch latest SZLCSC stock/type/description for all parts with LCSC numbers."""
        if self._refreshing_lcsc:
            self.logger.info("正在刷新元件信息，请稍候...")
            return
        if not self.store:
            self.init_store()

        selections = self.footprint_list.GetSelections()
        target_lcsc = set()
        if selections:
            for item in selections:
                lcsc = (self.partlist_data_model.get_lcsc(item) or "").strip().upper()
                if lcsc:
                    target_lcsc.add(lcsc)
            if not target_lcsc:
                self.logger.info("所选元件中没有已分配 LCSC 编号的元件。")
                return
            scope_label = "所选的"
        else:
            scope_label = "全部"

        refs_by_lcsc = {}
        for part in self.store.read_all():
            lcsc = (part.get("lcsc") or "").strip().upper()
            if not lcsc:
                continue
            if target_lcsc and lcsc not in target_lcsc:
                continue
            refs_by_lcsc.setdefault(lcsc, []).append(part["reference"])

        if not refs_by_lcsc:
            self.logger.info("当前工程没有已分配 LCSC 编号的元件。")
            return

        self._refreshing_lcsc = True
        self.upper_toolbar.EnableTool(ID_REFRESH_LCSC, False)
        self.gauge.SetValue(0)
        total = len(refs_by_lcsc)
        self.logger.info("开始从立创商城刷新%s %d 个唯一元件信息...", scope_label, total)

        def worker():
            api = LCSC_API()
            ok = 0
            failed = 0
            # Batch-fetch Basic/Extended class and description in 1 request per 50 codes
            pro_map = api.fetch_pro_lceda_batch(list(refs_by_lcsc.keys()))
            for idx, (lcsc, refs) in enumerate(refs_by_lcsc.items(), 1):
                if self._closing:
                    break
                pro_meta = pro_map.get(lcsc)
                stock = None
                part_type = pro_meta.get("type", "") if pro_meta else ""
                description = pro_meta.get("description", "") if pro_meta else ""

                res = api._query_lceda_search(lcsc, page=1, page_size=5)
                if res.get("success"):
                    for item in res.get("items") or []:
                        if str(item.get("code", "")).strip().upper() == lcsc:
                            stock = _parse_lceda_stock(item)
                            if not description:
                                description = item.get("name") or ""
                            break

                # Fallback to JLCPCB detail API for stock/type if LCEDA didn't return an exact hit
                if stock is None:
                    jlc = api.get_part_data(lcsc)
                    if jlc.get("success"):
                        jlc_data = jlc["data"].get("data") or {}
                        stock = jlc_data.get("stockCount")
                        if not part_type:
                            lib_type = jlc_data.get("componentLibraryType")
                            if lib_type == "base":
                                part_type = "Basic"
                            elif lib_type == "expand":
                                part_type = "Extended"
                        if not description:
                            description = jlc_data.get("describe") or ""

                if pro_meta or stock is not None:
                    stock_val = stock if stock is not None else ""
                    stock_str = str(stock_val)
                    self.store.save_part_details_cache(
                        lcsc, stock_val, part_type, description
                    )
                    for ref in refs:
                        self.store.set_stock(ref, stock_str)
                    ok += 1
                else:
                    self.logger.warning(
                        "刷新 %s 失败: %s", lcsc, res.get("msg", "No exact match found")
                    )
                    failed += 1

                pct = int(idx * 100 / total)
                if not self._closing:
                    wx.CallAfter(self.gauge.SetValue, pct)
                if idx < total and not self._closing:
                    time.sleep(0.15)

            def finish():
                self._refreshing_lcsc = False
                if self._closing:
                    return
                self.upper_toolbar.EnableTool(ID_REFRESH_LCSC, True)
                self.gauge.SetValue(0)
                self.populate_footprint_list()
                self.logger.info(
                    "立创商城元件信息刷新完成：成功 %d，失败 %d（共 %d）。",
                    ok,
                    failed,
                    total,
                )

            if not self._closing:
                wx.CallAfter(finish)

        Thread(target=worker, daemon=True).start()

    def manage_corrections(self, *_):
        """Manage corrections."""
        CorrectionManagerDialog(self, "").ShowModal()

    def manage_mappings(self, *_):
        """Manage footprint mappings."""
        PartMapperManagerDialog(self).ShowModal()

    def manage_settings(self, *_):
        """Manage settings."""
        SettingsDialog(self).ShowModal()

    def update_settings(self, e):
        """Update the settings on change."""
        if e.section not in self.settings:
            self.settings[e.section] = {}
        self.settings[e.section][e.setting] = e.value
        self.save_settings()

    def logbox_append(self, e):
        """Write text to the logbox."""
        self.logbox.WriteText(e.msg)

    def load_settings(self):
        """Load settings from settings.json."""
        with open(os.path.join(PLUGIN_PATH, "settings.json"), encoding="utf-8") as j:
            self.settings = json.load(j)

    def save_settings(self):
        """Save settings to settings.json."""
        with open(
            os.path.join(PLUGIN_PATH, "settings.json"), "w", encoding="utf-8"
        ) as j:
            json.dump(self.settings, j)

    def select_part(self, *_):
        """Select a part from the library and assign it to the selected footprint(s)."""
        selection = {}
        lcsc_numbers = set()
        for item in self.footprint_list.GetSelections():
            ref = self.partlist_data_model.get_reference(item)
            value = self.partlist_data_model.get_value(item)
            selection[ref] = value
            lcsc = self.partlist_data_model.get_lcsc(item)
            if lcsc:
                lcsc_numbers.add(lcsc)
        # Determine initial search keyword based on settings:
        # When "search_by_value" is enabled, always use Value keyword;
        # otherwise prefer existing LCSC number (default behavior).
        search_by_value = self.settings.get("general", {}).get("search_by_value", False)
        if search_by_value:
            initial_keyword = None  # fall back to Value via get_existing_selection
        else:
            initial_keyword = list(lcsc_numbers)[0] if len(lcsc_numbers) == 1 else None
        PartSelectorDialog(self, selection, initial_keyword=initial_keyword).ShowModal()

    def count_order_number_placeholders(self):
        """Count the JLC order/serial number placeholders."""
        count = 0
        board = self.pcbnew.GetBoard()
        drawings = board.Drawings() if hasattr(board, "Drawings") else board.GetDrawings()
        for drawing in iter_board_items(drawings):
            if drawing.IsOnLayer(kicad_pcbnew.F_SilkS) or drawing.IsOnLayer(
                kicad_pcbnew.B_SilkS
            ):
                if isinstance(drawing, kicad_pcbnew.PCB_TEXT):
                    if drawing.GetText().strip() == "JLCJLCJLCJLC":
                        self.logger.info(
                            "Found placeholder for order number at %.1f/%.1f.",
                            kicad_pcbnew.ToMM(drawing.GetCenter().x),
                            kicad_pcbnew.ToMM(drawing.GetCenter().y),
                        )
                        count += 1

                if (
                    isinstance(drawing, kicad_pcbnew.PCB_SHAPE)
                    and drawing.GetShape() == kicad_pcbnew.S_RECT
                ):
                    try:
                        is_filled = (
                            (hasattr(drawing, "IsFilled") and drawing.IsFilled())
                            or (hasattr(drawing, "IsSolidFill") and drawing.IsSolidFill())
                        )
                        if not is_filled:
                            continue
                    except Exception:
                        pass
                    corners = drawing.GetRectCorners()

                    top_left_x = min([p.x for p in corners], default=0)
                    top_left_y = min([p.y for p in corners], default=0)
                    bottom_right_x = max([p.x for p in corners], default=0)
                    bottom_right_y = max([p.y for p in corners], default=0)
                    width = kicad_pcbnew.ToMM(bottom_right_x - top_left_x)
                    height = kicad_pcbnew.ToMM(bottom_right_y - top_left_y)

                    if (
                        (width == 5 and height == 5)
                        or (width == 8 and height == 8)
                        or (width == 10 and height == 10)
                    ):
                        self.logger.info(
                            "Found placeholder for 2D barcode (%dmm x %dmm) at %.1f/%.1f.",
                            width,
                            height,
                            kicad_pcbnew.ToMM(drawing.GetCenter().x),
                            kicad_pcbnew.ToMM(drawing.GetCenter().y),
                        )
                        count += 1

                    if (width == 10 and height == 2) or (width == 2 and height == 10):
                        self.logger.info(
                            "Found placeholder for serial number at %.1f/%.1f.",
                            kicad_pcbnew.ToMM(drawing.GetCenter().x),
                            kicad_pcbnew.ToMM(drawing.GetCenter().y),
                        )
                        count += 1

        return count

    def generate_fabrication_data(self, *_):
        """Generate fabrication data."""
        try:
            warnings = self.fabrication.get_part_consistency_warnings()
            if warnings:
                result = wx.MessageBox(
                    "列表中存在相同 LCSC 编号但不同值的元件:\n"
                    + warnings
                    + "是否继续？",
                    "合理性检查",
                    wx.OK | wx.CANCEL | wx.CENTER,
                )
                if result == wx.CANCEL:
                    return

            if self.settings.get("general", {}).get("order_number"):
                count = self.count_order_number_placeholders()
                if count == 0:
                    result = wx.MessageBox(
                        "未找到 JLC 订单号/序列号占位符！是否继续？",
                        "JLC 订单号/序列号占位符",
                        wx.OK | wx.CANCEL | wx.CENTER,
                    )
                    if result == wx.CANCEL:
                        return
                elif count > 1:
                    result = wx.MessageBox(
                        "存在多个订单号/序列号占位符！是否继续？",
                        "JLC 订单号/序列号占位符",
                        wx.OK | wx.CANCEL | wx.CENTER,
                    )
                    if result == wx.CANCEL:
                        return

            self.fabrication.fill_zones()
            layer_selection = self.layer_selection.GetSelection()
            number = re.search(r"\d+", self.layer_selection.GetString(layer_selection))
            if number:
                layer_count = int(number.group(0))
            else:
                layer_count = None
            self.logger.info("Generating Gerber files...")
            self.fabrication.generate_geber(layer_count)
            self.logger.info("Generating Excellon files...")
            self.fabrication.generate_excellon()
            self.logger.info("Zipping Gerber and Excellon files...")
            self.fabrication.zip_gerber_excellon()
            self.logger.info("Generating CPL file...")
            self.fabrication.generate_cpl()
            self.logger.info("Generating BOM file...")
            self.fabrication.generate_bom()
            self.logger.info("All fabrication files generated successfully!")
            wx.MessageBox(
                "生产文件 (Gerber、Excellon、BOM、CPL) 生成成功！\n"
                f"输出目录: {self.fabrication.outputdir}",
                "成功",
                wx.OK | wx.ICON_INFORMATION,
            )
        except Exception as exc:
            import traceback
            err = traceback.format_exc()
            self.logger.error("Fabrication generation FAILED:\n%s", err)
            wx.MessageBox(
                f"生产文件生成失败:\n{exc}\n\n请查看日志面板了解详情。",
                "错误",
                wx.OK | wx.ICON_ERROR,
            )

    def copy_part_lcsc(self, *_):
        """Fetch part details from LCSC and show them in a modal."""
        for item in self.footprint_list.GetSelections():
            if lcsc := self.partlist_data_model.get_lcsc(item):
                if wx.TheClipboard.Open():
                    wx.TheClipboard.SetData(wx.TextDataObject(lcsc))
                    wx.TheClipboard.Close()

    def paste_part_lcsc(self, *_):
        """Paste a lcsc number from the clipboard to the current part."""
        text_data = wx.TextDataObject()
        if wx.TheClipboard.Open():
            success = wx.TheClipboard.GetData(text_data)
            wx.TheClipboard.Close()
        if success:
            if (lcsc := self.sanitize_lcsc(text_data.GetText())) != "":
                for item in self.footprint_list.GetSelections():
                    details = self.library.get_part_details(lcsc)
                    params = details.get("description", params_for_part(details))
                    reference = self.partlist_data_model.get_reference(item)
                    self.partlist_data_model.set_lcsc(
                        reference, lcsc, details["type"], details["stock"], params
                    )
                    self.store.set_lcsc(reference, lcsc)

    def add_correction(self, e):
        """Add part correction for the current part."""
        for item in self.footprint_list.GetSelections():
            if e.GetId() == ID_CONTEXT_MENU_ADD_ROT_BY_REFERENCE:
                if reference := self.partlist_data_model.get_reference(item):
                    CorrectionManagerDialog(
                        self, "^" + re.escape(reference) + "$"
                    ).ShowModal()
            elif e.GetId() == ID_CONTEXT_MENU_ADD_ROT_BY_PACKAGE:
                if footprint := self.partlist_data_model.get_footprint(item):
                    CorrectionManagerDialog(
                        self, "^" + re.escape(footprint)
                    ).ShowModal()
            elif e.GetId() == ID_CONTEXT_MENU_ADD_ROT_BY_NAME:
                if value := self.partlist_data_model.get_value(item):
                    CorrectionManagerDialog(self, re.escape(value)).ShowModal()

    def save_all_mappings(self, *_):
        """Save all mappings."""
        for item in self.partlist_data_model.get_all():
            value = item[1]
            footprint = item[2]
            lcsc = item[3]
            if footprint != "" and value != "" and lcsc != "":
                if self.library.get_mapping_data(footprint, value):
                    self.library.update_mapping_data(footprint, value, lcsc)
                else:
                    self.library.insert_mapping_data(footprint, value, lcsc)
        self.logger.info("All mappings saved")

    def export_to_schematic(self, *_):
        """Dialog to select schematics."""
        with wx.FileDialog(
            self,
            "选择原理图",
            self.project_path,
            self.schematic_name,
            "KiCad V6 Schematics (*.kicad_sch)|*.kicad_sch",
            wx.FD_OPEN | wx.FD_FILE_MUST_EXIST | wx.FD_MULTIPLE,
        ) as openFileDialog:
            if openFileDialog.ShowModal() == wx.CANCEL:
                return
            paths = openFileDialog.GetPaths()
            SchematicExport(self).load_schematic(paths)

    def add_foot_mapping(self, *_):
        """Add a footprint mapping."""
        for item in self.footprint_list.GetSelections():
            footprint = self.partlist_data_model.get_footprint(item)
            value = self.partlist_data_model.get_value(item)
            lcsc = self.partlist_data_model.get_lcsc(item)
            if footprint != "" and value != "" and lcsc != "":
                if self.library.get_mapping_data(footprint, value):
                    self.library.update_mapping_data(footprint, value, lcsc)
                else:
                    self.library.insert_mapping_data(footprint, value, lcsc)

    def search_foot_mapping(self, *_):
        """Search for a footprint mapping."""
        for item in self.footprint_list.GetSelections():
            reference = self.partlist_data_model.get_reference(item)
            footprint = self.partlist_data_model.get_footprint(item)
            value = self.partlist_data_model.get_value(item)
            if footprint != "" and value != "":
                if self.library.get_mapping_data(footprint, value):
                    lcsc = self.library.get_mapping_data(footprint, value)[2]
                    self.store.set_lcsc(reference, lcsc)
                    self.logger.info("Found %s", lcsc)
                    details = self.library.get_part_details(lcsc)
                    params = details.get("description", params_for_part(details))
                    self.partlist_data_model.set_lcsc(
                        reference, lcsc, details["type"], details["stock"], params
                    )

    def sanitize_lcsc(self, lcsc_PN):
        """Sanitize a given LCSC number using a regex."""
        m = re.search("C\\d+", lcsc_PN, re.IGNORECASE)
        if m:
            return m.group(0)
        return ""

    def OnRightDown(self, *_):
        """Right click context menu for action on parts table."""
        right_click_menu = wx.Menu()

        copy_lcsc = wx.MenuItem(
            right_click_menu, ID_CONTEXT_MENU_COPY_LCSC, "复制 LCSC 编号"
        )
        right_click_menu.Append(copy_lcsc)
        right_click_menu.Bind(wx.EVT_MENU, self.copy_part_lcsc, copy_lcsc)

        paste_lcsc = wx.MenuItem(
            right_click_menu, ID_CONTEXT_MENU_PASTE_LCSC, "粘贴 LCSC 编号"
        )
        right_click_menu.Append(paste_lcsc)
        right_click_menu.Bind(wx.EVT_MENU, self.paste_part_lcsc, paste_lcsc)

        correction_by_reference = wx.MenuItem(
            right_click_menu,
            ID_CONTEXT_MENU_ADD_ROT_BY_REFERENCE,
            "按位号添加修正",
        )
        right_click_menu.Append(correction_by_reference)
        right_click_menu.Bind(wx.EVT_MENU, self.add_correction, correction_by_reference)

        correction_by_package = wx.MenuItem(
            right_click_menu,
            ID_CONTEXT_MENU_ADD_ROT_BY_PACKAGE,
            "按封装添加修正",
        )
        right_click_menu.Append(correction_by_package)
        right_click_menu.Bind(wx.EVT_MENU, self.add_correction, correction_by_package)

        correction_by_name = wx.MenuItem(
            right_click_menu, ID_CONTEXT_MENU_ADD_ROT_BY_NAME, "按名称添加修正"
        )
        right_click_menu.Append(correction_by_name)
        right_click_menu.Bind(wx.EVT_MENU, self.add_correction, correction_by_name)

        find_mapping = wx.MenuItem(
            right_click_menu, ID_CONTEXT_MENU_FIND_MAPPING, "从映射查找 LCSC"
        )
        right_click_menu.Append(find_mapping)
        right_click_menu.Bind(wx.EVT_MENU, self.search_foot_mapping, find_mapping)

        add_mapping = wx.MenuItem(
            right_click_menu, ID_CONTEXT_MENU_ADD_MAPPING, "添加封装映射"
        )
        right_click_menu.Append(add_mapping)
        right_click_menu.Bind(wx.EVT_MENU, self.add_foot_mapping, add_mapping)

        self.footprint_list.PopupMenu(right_click_menu)
        right_click_menu.Destroy()  # destroy to avoid memory leak

    def init_logger(self):
        """Initialize logger to log into textbox."""
        root = logging.getLogger()
        # Clear any existing handlers that might be problematic
        root.handlers.clear()
        root.setLevel(logging.DEBUG)

        formatter = logging.Formatter(
            "%(asctime)s - %(levelname)s - %(funcName)s -  %(message)s",
            datefmt="%Y.%m.%d %H:%M:%S",
        )
        # Only add stderr handler if stderr is available
        if sys.stderr is not None:
            self.logging_handler1 = logging.StreamHandler(sys.stderr)
            self.logging_handler1.setLevel(logging.DEBUG)
            self.logging_handler1.setFormatter(formatter)
            root.addHandler(self.logging_handler1)

        self.logging_handler2 = LogBoxHandler(self)
        self.logging_handler2.setLevel(logging.DEBUG)
        self.logging_handler2.setFormatter(formatter)
        root.addHandler(self.logging_handler2)

        self.logger = logging.getLogger(__name__)

    def __del__(self):
        """Cleanup."""
        pass


class LogBoxHandler(logging.StreamHandler):
    """Logging class for the logging textbox at th ebottom of the mainwindow."""

    def __init__(self, event_destination):
        logging.StreamHandler.__init__(self)
        self.event_destination = event_destination

    def emit(self, record):
        """Marshal the event over to the main thread."""
        msg = self.format(record)
        wx.QueueEvent(self.event_destination, LogboxAppendEvent(msg=f"{msg}\n"))
