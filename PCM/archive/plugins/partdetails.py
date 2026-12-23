"""Contains the part details modal dialog."""

import logging
from pathlib import Path
import webbrowser

import wx  # pylint: disable=import-error
import wx.dataview  # pylint: disable=import-error

from .helpers import HighResWxSize, loadBitmapScaled
from .lcsc_api import (
    LCSC_API,
    extract_szlcsc_cache_fields,
    extract_szlcsc_datasheet,
)


class PartDetailsDialog(wx.Dialog):
    """The part details dialog class."""

    def __init__(self, parent, part, url="", datasheet=""):
        wx.Dialog.__init__(
            self,
            parent,
            id=wx.ID_ANY,
            title="JLCPCB 元件详情",
            pos=wx.DefaultPosition,
            size=HighResWxSize(parent.window, wx.Size(1000, 800)),
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER | wx.STAY_ON_TOP,
        )

        self.logger = logging.getLogger(__name__)
        self.parent = parent
        self.part = part
        self.datasheet_path = Path(self.parent.project_path) / "datasheets"
        self.lcsc_api = LCSC_API()
        self.pdfurl = datasheet
        self.pageurl = url
        self.picture = None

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
        # ----------------------- Properties List -----------------------------
        # ---------------------------------------------------------------------
        self.data_list = wx.dataview.DataViewListCtrl(
            self,
            wx.ID_ANY,
            wx.DefaultPosition,
            wx.DefaultSize,
            style=wx.dataview.DV_SINGLE,
        )
        self.property = self.data_list.AppendTextColumn(
            "Property",
            mode=wx.dataview.DATAVIEW_CELL_INERT,
            width=int(self.parent.scale_factor * 200),
            align=wx.ALIGN_LEFT,
        )
        self.value = self.data_list.AppendTextColumn(
            "Value",
            mode=wx.dataview.DATAVIEW_CELL_INERT,
            width=int(self.parent.scale_factor * 300),
            align=wx.ALIGN_LEFT,
        )

        # ---------------------------------------------------------------------
        # ------------------------- Right side ------------------------------
        # ---------------------------------------------------------------------
        self.image = wx.StaticBitmap(
            self,
            wx.ID_ANY,
            loadBitmapScaled("placeholder.png", self.parent.scale_factor, static=True),
            wx.DefaultPosition,
            HighResWxSize(parent.window, wx.Size(200, 200)),
            0,
        )

        self.openpage_button = wx.Button(
            self,
            wx.ID_ANY,
            "打开立创商城页面",
            wx.DefaultPosition,
            wx.DefaultSize,
            0,
        )

        self.openpage_button.Bind(wx.EVT_BUTTON, self.openpage)

        self.openpage_button.SetBitmap(
            loadBitmapScaled(
                "mdi-earth.png",
                self.parent.scale_factor,
            )
        )
        self.openpage_button.SetBitmapMargins((2, 0))

        # ---------------------------------------------------------------------
        # ------------------------ Layout and Sizers --------------------------
        # ---------------------------------------------------------------------

        right_side_layout = wx.BoxSizer(wx.VERTICAL)
        right_side_layout.Add(self.image, 10, wx.ALL | wx.EXPAND, 5)
        right_side_layout.AddStretchSpacer(50)

        right_side_layout.Add(
            self.openpage_button, 5, wx.LEFT | wx.RIGHT | wx.EXPAND, 5
        )
        layout = wx.BoxSizer(wx.HORIZONTAL)
        layout.Add(self.data_list, 30, wx.ALL | wx.EXPAND, 5)
        layout.Add(right_side_layout, 10, wx.ALL | wx.EXPAND, 5)

        self.SetSizer(layout)
        self.Layout()
        self.Centre(wx.BOTH)

        # Add Ctrl+C support
        copy_id = wx.NewIdRef()
        self.Bind(wx.EVT_MENU, self.copy_to_clipboard, id=copy_id)
        accel_tbl = wx.AcceleratorTable([(wx.ACCEL_CTRL, ord("C"), copy_id)])
        self.SetAcceleratorTable(accel_tbl)

        self.get_part_data()

    def quit_dialog(self, *_):
        """Close the dialog."""
        if self.IsModal():
            self.EndModal(0)
        self.Destroy()

    def copy_to_clipboard(self, event):
        """Copy selected rows to clipboard."""
        if self.data_list.GetSelectedItemsCount() > 0:
            text = []
            for item in self.data_list.GetSelections():
                row = self.data_list.ItemToRow(item)
                val = self.data_list.GetTextValue(row, 1)
                text.append(f"{val}")

            clip_text = "\n".join(text)
            if wx.TheClipboard.Open():
                wx.TheClipboard.SetData(wx.TextDataObject(clip_text))
                wx.TheClipboard.Close()



    def openpage(self, *_):
        """Open the linked LCSC page in the browser and close the dialog."""
        if self.pageurl:
            self.logger.info("opening LCSC page for %s", str(self.part))
            webbrowser.open(str(self.pageurl))
        else:
            self.logger.warning("No LCSC page URL available for %s", str(self.part))
        self.quit_dialog()

    def get_scaled_bitmap(self, url, width, height):
        """Download a picture from a URL and convert it into a wx Bitmap."""
        io_bytes = self.lcsc_api.download_bitmap(url)
        if not io_bytes:
            return None
        image = wx.Image(io_bytes)
        if not image.IsOk():
            return None
        image = image.Scale(width, height, wx.IMAGE_QUALITY_HIGH)
        result = wx.Bitmap(image)
        return result if result.IsOk() else None

    def get_part_data(self):
        """Get part data from the SZLCSC API and parse it into the table, picture and PDF link."""
        result = self.lcsc_api.get_part_data_szlcsc(self.part)
        if not result.get("success"):
            self.report_part_data_fetch_error(result.get("msg", "Unknown error"))
            return

        item = result["data"]
        vo = item.get("productVO") or {}

        # Write fetched details back to the local project cache so the main list updates too
        store = getattr(self.parent, "store", None)
        if store is not None:
            cache_fields = extract_szlcsc_cache_fields(vo)
            try:
                store.save_part_details_cache(
                    self.part,
                    cache_fields["stock"],
                    cache_fields["type"],
                    cache_fields["description"],
                )
            except Exception as exc:
                self.logger.warning("Failed to update cache for %s: %s", self.part, exc)

        parameters = {
            "productCode": "LCSC Part",
            "productModel": "MFR.Part",
            "productGradePlateName": "Brand",
            "encapsulationModel": "Package",
            "productType": "Category",
            "productName": "Description",
            "stockNumber": "Stock",
        }

        smt_label = vo.get("smtLabel", "")
        if smt_label:
            self.data_list.AppendItem(["Type", smt_label])

        for k, v in parameters.items():
            val = vo.get(k)
            if val is not None:
                self.data_list.AppendItem([v, str(val)])

        prices = vo.get("productPriceList") or []
        for p in prices:
            if not isinstance(p, dict):
                continue
            start = p.get("spuStartNumber") or p.get("number", 1)
            price_val = p.get("productPrice")
            if price_val is None:
                continue
            self.data_list.AppendItem([f"Price for >{start}", f"¥{price_val}"])

        picture = vo.get("bigImageUrl") or vo.get("breviaryImageUrl") or ""
        if picture:
            if picture.startswith("//"):
                picture = "https:" + picture
            try:
                bmp = self.get_scaled_bitmap(
                    picture,
                    int(200 * self.parent.scale_factor),
                    int(200 * self.parent.scale_factor),
                )
                if bmp is not None:
                    self.image.SetBitmap(bmp)
            except Exception as exc:
                self.logger.warning("Part image decode failed for %s: %s", self.part, exc)

        _pdfurl = extract_szlcsc_datasheet(vo)
        _pageurl = f"https://item.szlcsc.com/{vo.get('productId')}.html" if vo.get("productId") else ""

        if not self.pdfurl:
            self.pdfurl = _pdfurl
        if not self.pageurl:
            self.pageurl = _pageurl

    def report_part_data_fetch_error(self, reason):
        """Spawn a message box with an erro message if the fetch fails."""
        wx.MessageBox(
            f"Failed to download part detail from the JLCPCB API ({reason})\r\n"
            f"We looked for a part named:\r\n{self.part}\r\n[hint: did you fill in the LCSC field correctly?]",
            "Error",
            style=wx.ICON_ERROR,
        )
        self.EndModal(-1)
