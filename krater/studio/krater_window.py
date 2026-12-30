#!/usr/bin/env python3
"""Native GTK3 + WebKit2 desktop window for Krater Studio with seamless dark titlebar."""
import base64
import json
import os
from pathlib import Path

import gi
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import Gdk, GdkPixbuf, Gtk, WebKit2

PORT = int(os.environ.get("KRATER_STUDIO_PORT", "8090"))
URL = f"http://127.0.0.1:{PORT}"
DATA_DIR = Path.home() / ".config/krater/webview-data"
CACHE_DIR = Path.home() / ".cache/krater/webview-cache"
PNG_ICON = Path.home() / ".local/share/icons/hicolor/256x256/apps/krater-studio-hex.png"
SVG_ICON = Path(__file__).resolve().parent / "icon.svg"

HEADER_CSS = b"""
window, .background {
    background-color: #0b0d13;
    color: #e5e7eb;
}
headerbar {
    background-image: none;
    background-color: #0f121a;
    color: #e5e7eb;
    border-bottom: 1px solid #1c2230;
    box-shadow: none;
    min-height: 36px;
    padding: 0 8px;
}
headerbar:backdrop {
    background-color: #0c0f16;
    color: #94a3b8;
}
headerbar .title {
    font-size: 13px;
    font-weight: 600;
    color: #e5e7eb;
}
headerbar button.titlebutton {
    background-image: none;
    background-color: transparent;
    border: none;
    box-shadow: none;
    color: #94a3b8;
    min-width: 28px;
    min-height: 28px;
    border-radius: 6px;
    padding: 0;
}
headerbar button.titlebutton:hover {
    background-color: #1c2230;
    color: #ffffff;
}
headerbar button.titlebutton.close:hover {
    background-color: #dc2626;
    color: #ffffff;
}
"""


class KraterWindow(Gtk.Window):
    def __init__(self):
        super().__init__(title="Krater Studio")
        self.set_default_size(1260, 830)
        self.set_position(Gtk.WindowPosition.CENTER)

        settings = Gtk.Settings.get_default()
        if settings:
            settings.set_property("gtk-application-prefer-dark-theme", True)

        for candidate in (PNG_ICON, SVG_ICON):
            if candidate.exists():
                try:
                    self.set_icon_from_file(str(candidate))
                    break
                except Exception:
                    pass

        css = Gtk.CssProvider()
        css.load_from_data(HEADER_CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        hb = Gtk.HeaderBar()
        hb.set_show_close_button(True)
        hb.set_decoration_layout(":minimize,maximize,close")
        hb.set_title("Krater Studio")
        self.set_titlebar(hb)

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        dm = WebKit2.WebsiteDataManager(
            base_data_directory=str(DATA_DIR),
            base_cache_directory=str(CACHE_DIR),
        )
        ctx = WebKit2.WebContext.new_with_website_data_manager(dm)
        ucm = WebKit2.UserContentManager()
        ucm.register_script_message_handler("kraterImage")
        ucm.connect("script-message-received::kraterImage", self._on_image_action)
        ucm.register_script_message_handler("kraterFolder")
        ucm.connect("script-message-received::kraterFolder", self._on_pick_folder)
        ucm.register_script_message_handler("kraterExport")
        ucm.connect("script-message-received::kraterExport", self._on_export_file)
        web = WebKit2.WebView(web_context=ctx, user_content_manager=ucm)

        ws = web.get_settings()
        ws.set_enable_developer_extras(False)
        ws.set_enable_javascript(True)
        ws.set_enable_write_console_messages_to_stdout(False)
        ws.set_javascript_can_access_clipboard(True)

        bg = Gdk.RGBA()
        bg.parse("#0b0d13")
        web.set_background_color(bg)

        # Lock WebView strictly to local Krater Studio loopback origin (no external browsing/trackers)
        def on_decide_policy(_view, decision, decision_type):
            if decision_type in (
                WebKit2.PolicyDecisionType.NAVIGATION_ACTION,
                WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION,
            ):
                uri = decision.get_navigation_action().get_request().get_uri() or ""
                if not (uri.startswith(f"http://127.0.0.1:{PORT}") or uri.startswith("about:") or uri.startswith("blob:")):
                    decision.ignore()
                    return True
            return False

        web.connect("decide-policy", on_decide_policy)
        web.load_uri(URL)
        self.web = web
        self.connect("key-press-event", self._on_key_press)
        self.add(web)

    def _on_key_press(self, _widget, event):
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if ctrl and event.keyval in (Gdk.KEY_v, Gdk.KEY_V):
            cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
            if cb.wait_is_image_available():
                pixbuf = cb.wait_for_image()
                if pixbuf is not None:
                    ok, buf = pixbuf.save_to_bufferv("png", [], [])
                    if ok:
                        b64 = base64.b64encode(bytes(buf)).decode("ascii")
                        data_url = f"data:image/png;base64,{b64}"
                        self.web.run_javascript(
                            f"window.kraterAttachImage && window.kraterAttachImage({json.dumps(data_url)});",
                            None,
                            None,
                        )
                        return True
        return False

    def _on_image_action(self, _ucm, js_result):
        try:
            payload = json.loads(js_result.get_js_value().to_string())
            action = payload.get("action")
            data_url = payload.get("dataUrl", "")
            if "," not in data_url:
                return
            raw = base64.b64decode(data_url.split(",", 1)[1])
            if action == "copy":
                loader = GdkPixbuf.PixbufLoader()
                loader.write(raw)
                loader.close()
                pixbuf = loader.get_pixbuf()
                if pixbuf is not None:
                    cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
                    cb.set_image(pixbuf)
                    cb.store()
            elif action == "save":
                dlg = Gtk.FileChooserDialog(
                    title="Save Image",
                    parent=self,
                    action=Gtk.FileChooserAction.SAVE,
                )
                dlg.add_buttons(
                    Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                    Gtk.STOCK_SAVE, Gtk.ResponseType.OK,
                )
                dlg.set_do_overwrite_confirmation(True)
                dlg.set_current_name("krater-image.png")
                if dlg.run() == Gtk.ResponseType.OK:
                    Path(dlg.get_filename()).write_bytes(raw)
                dlg.destroy()
        except Exception:
            pass

    def _on_export_file(self, _ucm, js_result):
        try:
            payload = json.loads(js_result.get_js_value().to_string())
            filename = payload.get("filename") or "krater-session.md"
            content = payload.get("content") or ""
            dlg = Gtk.FileChooserDialog(
                title="Export Session as Markdown",
                parent=self,
                action=Gtk.FileChooserAction.SAVE,
            )
            dlg.add_buttons(
                Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                Gtk.STOCK_SAVE, Gtk.ResponseType.OK,
            )
            dlg.set_do_overwrite_confirmation(True)
            dlg.set_current_name(filename)
            if dlg.run() == Gtk.ResponseType.OK:
                Path(dlg.get_filename()).write_text(content, encoding="utf-8")
                self.web.run_javascript("window.toast && window.toast('Exported Markdown file!');", None, None)
            dlg.destroy()
        except Exception:
            pass

    def _on_pick_folder(self, _ucm, _js_result):
        try:
            dlg = Gtk.FileChooserDialog(
                title="Select Workspace Folder",
                parent=self,
                action=Gtk.FileChooserAction.SELECT_FOLDER,
            )
            dlg.add_buttons(
                Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                Gtk.STOCK_OPEN, Gtk.ResponseType.OK,
            )
            if dlg.run() == Gtk.ResponseType.OK:
                folder = dlg.get_filename()
                if folder:
                    self.web.run_javascript(
                        f"window.kraterSetWorkspace && window.kraterSetWorkspace({json.dumps(folder)});",
                        None,
                        None,
                    )
            dlg.destroy()
        except Exception:
            pass


def main():
    Gdk.set_program_class("KraterStudio")
    win = KraterWindow()
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()


if __name__ == "__main__":
    main()
