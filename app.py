from __future__ import annotations

import ctypes
import json
import re
import sys
import winreg
from pathlib import Path
from typing import Any, Literal 
from PIL import Image, ImageOps
from PyQt6.QtCore import Qt, QSize, QMimeData
from PyQt6.QtGui import QAction, QClipboard, QFont, QIcon, QKeySequence, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSplitter,
    QStatusBar,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from img_ops import read_metadata, parse_prompt_text, parse_jade_dict, format_other_props, parse_comfyui_prompt_graph, extract_prompts_from_ksamplers

APP_NAME = "NV Prompt Reader"
APP_VERSION = "2.0"
DEV_MODE = False

SUPPORTED_EXTS = (".png", ".jpg", ".jpeg", ".webp")
CONTEXT_MENU_NAME = "AI Prompt"
BASE_REG = r"Software\Classes"


THEMES: dict[str, dict[str, str]] = {
    "light": {
        "bg": "#f7f8fa",
        "surface": "#ffffff",
        "surface_alt": "#eef2f6",
        "menu_hover": "#e5eaf0",
        "menu_pressed": "#d8e0e8",
        "border": "#d0d7de",
        "btn_border": "#c8d1dc",
        "text": "#1b1f23",
        "muted": "#9aa4b2",
    },
    "dark": {
        "bg": "#333333",
        "surface": "#252526",
        "surface_alt": "#494949",
        "menu_hover": "#08ad68",
        "menu_pressed": "#2d2d2d",
        "border": "#303030",
        "btn_border": "#444444",
        "text": "#e1e6ec",
        "muted": "#707070",
    },
}

QSS_TEMPLATE = """
    QWidget {{ background-color: {bg}; color: {text}; font-size: 10pt; }}
    QMenuBar {{ background-color: {bg}; color: {text}; border-bottom: 1px solid {border}; }}
    QMenuBar::item {{ background-color: transparent; padding: 4px 8px; }}
    QMenuBar::item:selected {{ background-color: {menu_hover}; color: {text}; }}
    QMenuBar::item:pressed {{ background-color: {menu_pressed}; }}
    QMenu {{ background-color: {surface}; color: {text}; border: 1px solid {border}; }}
    QMenu::item {{ padding: 5px 18px; }}
    QMenu::item:selected {{ background-color: {menu_hover}; color: {text}; }}
    QMenu::separator {{ height: 1px; background-color: {border}; margin: 3px 6px; }}
    QTextEdit, QComboBox {{ background-color: {surface}; border: 1px solid {border}; border-radius: 10px; padding: 4px; }}
    QPushButton {{ background-color: {surface_alt}; border: 1px solid {btn_border}; border-radius: 6px; padding: 4px 10px; }}
    QPushButton:hover {{ background-color: {menu_hover}; }}
    QPushButton:disabled {{ color: {muted}; }}
    QFrame {{ border-color: {border}; }}
"""

# --- Utils ---

def natural_sort_key(path: Path) -> list[Any]:
    return [
        int(part) if part.isdigit() else part.lower()
        for part in re.split(r"(\d+)", path.name)
    ]


def scan_directory_images(target_file: Path | None) -> list[Path]:
    """Return sorted sibling image paths in the target file's directory."""
    if not target_file or not target_file.parent.exists():
        return []
    files = [
        p
        for p in target_file.parent.iterdir()
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS
    ]
    files.sort(key=natural_sort_key)
    return files


def build_qss(theme_name: Literal["light","dark"]="dark") -> str:
    palette = THEMES.get(theme_name, THEMES["light"])
    return QSS_TEMPLATE.format(**palette)

# --- Win Helpers ---

def _script_command() -> str:
    python_exe = Path(sys.executable)
    # using pythonw.exe when available to avoid console windows on launch
    pythonw = python_exe.with_name("pythonw.exe")
    runner = pythonw if (pythonw.exists() and not DEV_MODE) else python_exe
    script_path = Path(__file__).resolve()
    return f'"{runner}" "{script_path}" "%1"'

 

def add_context_menu() -> tuple[bool, str]:
    if sys.platform != "win32":
        return False, "Context menu registration is only supported on Windows."
    ico_path = Path(__file__).resolve().with_name("icon.ico")

    cmd = _script_command()
    icon = str(ico_path) if ico_path.exists() else  str(Path(sys.executable).resolve())
    
    try:
        for ext in (".png", ".jpg", ".jpeg"):
            shell_key_path = rf"{BASE_REG}\SystemFileAssociations\{ext}\shell\{CONTEXT_MENU_NAME}"
            cmd_key_path = rf"{shell_key_path}\command"

            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, shell_key_path) as shell_key:
                winreg.SetValueEx(shell_key, "Icon", 0, winreg.REG_SZ, icon)

            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, cmd_key_path) as cmd_key:
                winreg.SetValue(cmd_key, "", winreg.REG_SZ, cmd)

        return True, "Context menu with icon enabled for PNG, JPG, and JPEG."
    except OSError as exc:
        return False, str(exc)


def remove_context_menu() -> tuple[bool, str]:
    if sys.platform != "win32":
        return False, "Context menu removal is only supported on Windows."
    try:
        for ext in (".png", ".jpg", ".jpeg"):
            shell_root = rf"{BASE_REG}\SystemFileAssociations\{ext}\shell\{CONTEXT_MENU_NAME}"
            cmd_key = rf"{shell_root}\command"
            for target in (cmd_key, shell_root):
                try:
                    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, target)
                except FileNotFoundError:
                    pass
        return True, "Context menu removed."
    except OSError as exc:
        return False, str(exc)

def pil_to_pixmap(img: Image.Image, max_size: QSize) -> QPixmap:
    """Convert a PIL image (with EXIF orientation applied) to a scaled QPixmap."""
    oriented = ImageOps.exif_transpose(img).convert("RGBA")
    thumb = oriented.copy()
    thumb.thumbnail((max_size.width(), max_size.height()), Image.Resampling.LANCZOS)
    data = thumb.tobytes("raw", "RGBA")
    from PyQt6.QtGui import QImage

    qimg = QImage(data, thumb.width, thumb.height, QImage.Format.Format_RGBA8888)
    return QPixmap.fromImage(qimg)


# --- GUI Main Window ---

class PromptReaderWindow(QMainWindow):
    def __init__(self, initial_file: Path | None = None) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} — {APP_VERSION}")
        self.resize(680, 560)
        self.setMinimumSize(500, 500)

        icon_path = Path(__file__).with_name("icon.ico")
        if icon_path.exists():
            self.setWindowIcon(QIcon(str(icon_path)))

        self.playlist: list[Path] = []
        self.current_index: int = -1
        self.dark_mode: bool = True

        self._build_menu()
        self._build_ui()
        self._bind_shortcuts()
        self._toggle_theme(self.dark_mode)

        if initial_file and initial_file.exists():
            self.load_directory_and_file(initial_file)
        else:
            self._update_nav_controls()
            self.statusBar().showMessage(
                "Ready. Open an image (Ctrl+O) or pass a file path via CLI."
            )

 
    def _build_menu(self) -> None:
        menubar = self.menuBar()

        file_menu = menubar.addMenu("&File")
        open_act = QAction("&Open Image...", self)
        open_act.setShortcut(QKeySequence.StandardKey.Open)
        open_act.triggered.connect(self._on_open_dialog)
        file_menu.addAction(open_act)

        file_menu.addSeparator()
        exit_act = QAction("E&xit", self)
        exit_act.setShortcut(QKeySequence.StandardKey.Quit)
        exit_act.triggered.connect(self.close)
        file_menu.addAction(exit_act)

        view_menu = menubar.addMenu("&View")
        self.theme_act = QAction("Dark Mode", self, checkable=True)
        self.theme_act.setChecked(self.dark_mode)

        self.theme_act.triggered.connect(self._toggle_theme)
        view_menu.addAction(self.theme_act)

        tools_menu = menubar.addMenu("&Config")
        enable_cm_act = QAction("Enable Windows Context Menu", self)
        enable_cm_act.triggered.connect(self._on_enable_context_menu)
        tools_menu.addAction(enable_cm_act)

        disable_cm_act = QAction("Disable Windows Context Menu", self)
        disable_cm_act.triggered.connect(self._on_disable_context_menu)
        tools_menu.addAction(disable_cm_act)

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(10, 10, 10, 6)
        root_layout.setSpacing(8)

        # multi-image directory crawling
        nav_bar = QHBoxLayout()
        nav_bar.setSpacing(6)

        self.btn_open = QPushButton("Open...")
        self.btn_open.clicked.connect(self._on_open_dialog)

        self.btn_rescan = QPushButton("↻")
        self.btn_rescan.setToolTip("Refresh images in current directory (F5)")
        self.btn_rescan.clicked.connect(self.rescan_directory)

        self.btn_prev = QPushButton("◀")
        self.btn_prev.setToolTip("Previous image in folder (Left Arrow)")
        self.btn_prev.clicked.connect(self.prev_image)

        self.file_combo = QComboBox()
        self.file_combo.setMinimumWidth(200)
        self.file_combo.setMinimumHeight(30)
        self.file_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.file_combo.currentIndexChanged.connect(self._on_combo_changed)

        self.lbl_counter = QLabel("0 / 0")
        self.lbl_counter.setMinimumWidth(64) 
        self.lbl_counter.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_counter.setStyleSheet("color: #7e7e7e;")

        self.btn_next = QPushButton("▶")
        self.btn_next.setToolTip("Next image in folder (Right Arrow)")
        self.btn_next.clicked.connect(self.next_image) 

        nav_bar.addWidget(self.btn_prev)
        nav_bar.addWidget(self.file_combo, stretch=1)
        nav_bar.addWidget(self.btn_next)
        nav_bar.addWidget(self.lbl_counter)
        nav_bar.addSpacing(100)
        nav_bar.addWidget(self.btn_rescan)
        nav_bar.addWidget(self.btn_open) 

        root_layout.addLayout(nav_bar)
        splitter = QSplitter(Qt.Orientation.Horizontal)
        root_layout.addWidget(splitter, stretch=1)

        # Imag preview pane
        left_panel = QFrame() 
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(4, 4, 4, 4)

        self.lbl_preview = QLabel("Select or open an image")
        self.lbl_preview.wordWrap()
        self.lbl_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_preview.setMinimumSize(250, 250)
        self.lbl_preview.setFrameShape(QFrame.Shape.StyledPanel)
        self.lbl_preview.setStyleSheet(f"border: 1px solid #444444; border-radius: 15px;")

        self.lbl_img_meta = QLabel("")
        self.lbl_img_meta.setWordWrap(True) 
        self.lbl_img_meta.setStyleSheet("font-size: 8pt; color: #7e7e7e;")

        left_layout.addWidget(self.lbl_img_meta)
        left_layout.addWidget(self.lbl_preview, stretch=1)

        splitter.addWidget(left_panel)

        # Metadata pane 
        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(4, 4, 4, 4)
        right_layout.setSpacing(6)

        self.pos_box, pos_header = self._make_section(
            "Positive Prompt", min_height=110, accent_color="#08ad68"
        )
        self.neg_box, neg_header = self._make_section(
            "Negative Prompt", min_height=75, accent_color="#c21734"
        )
        self.param_box, param_header = self._make_section(
            "Parameters / Metadata", min_height=140, accent_color=None, has_drop=True
        ) 
        
        right_layout.addLayout(pos_header)
        right_layout.addWidget(self.pos_box, stretch=3)
        right_layout.addLayout(neg_header)
        right_layout.addWidget(self.neg_box, stretch=2)
        right_layout.addLayout(param_header)
        right_layout.addWidget(self.param_box, stretch=3)

        splitter.addWidget(right_panel)
        splitter.setSizes([250, 400]) 
        self.setStatusBar(QStatusBar(self))
        self.statusBar().setStyleSheet("font-size: 8pt;")

    def _apply_fallback_text(self, text:str):
        self.param_box.setPlainText(text) 

    def _populate_fallback_nodes(self, candidates: list[tuple[str, str, str]]= [], summery:str="")->bool:
        """
        candidates: list of (node_id, label, full_text)
        """
        if not isinstance(candidates,list) :
            candidates = [] 
        
        if summery:
            candidates = [("","Auto Summery",summery)]+candidates
        
        self.cmb_fallback_nodes.blockSignals(True)
        self.cmb_fallback_nodes.clear()
        for node_id, label, full_text in candidates:
            self.cmb_fallback_nodes.addItem(f"{label}", userData=full_text)
        self.cmb_fallback_nodes.blockSignals(False)

        has_items = self.cmb_fallback_nodes.count() > 0 
        self.cmb_fallback_nodes.setVisible(has_items)

        if has_items:
            self.cmb_fallback_nodes.setCurrentIndex(0)
            self._apply_fallback_text(self.cmb_fallback_nodes.itemData(0))
            return True
        return False 
 


    def _on_fallback_node_selected(self, index: int):
        if index >= 0:
            text = self.cmb_fallback_nodes.itemData(index)
            if isinstance(text, str):
                self._apply_fallback_text(text)

    def _make_section(
        self, title: str, min_height: int, accent_color: str | None, has_drop:bool=False,
    ) -> tuple[QTextEdit, QHBoxLayout]:
        header = QHBoxLayout()
        lbl = QLabel(title)
        lbl.setFont(QFont(lbl.font().family(), lbl.font().pointSize(), QFont.Weight.Bold))
        if accent_color:
            lbl.setStyleSheet(f"color: {accent_color};")
 
        btn_copy = QPushButton("⧉")
        btn_copy.setToolTip("Copy to clipboard")
        btn_copy.setFixedSize(30,30)
        btn_copy.setFixedWidth(36)

        if has_drop:
            self.cmb_fallback_nodes = QComboBox()
            self.cmb_fallback_nodes.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            self.cmb_fallback_nodes.setMinimumWidth(200)
            self.cmb_fallback_nodes.currentIndexChanged.connect(self._on_fallback_node_selected)

        editor = QTextEdit()
        editor.setReadOnly(True)
        editor.setMinimumHeight(min_height)
        btn_copy.clicked.connect(lambda: self._copy_text(editor.toPlainText(), title))


        header.addWidget(btn_copy)
        header.addWidget(lbl) 
        if has_drop:
            header.addWidget(self.cmb_fallback_nodes)
        return editor, header

    def _bind_shortcuts(self) -> None:
        QShortcut(QKeySequence(Qt.Key.Key_Left), self, activated=self.prev_image)
        QShortcut(QKeySequence(Qt.Key.Key_Right), self, activated=self.next_image)
        QShortcut(QKeySequence(Qt.Key.Key_F5), self, activated=self.rescan_directory)

    def _apply_theme(self) -> None: 
        app = QApplication.instance()
        if not isinstance(app, QApplication):
            return

        if self.dark_mode: 
            app.setStyleSheet(build_qss("dark"))
        else:
            app.setStyleSheet(build_qss("light"))

    def _toggle_theme(self, checked: bool) -> None: 
        self.dark_mode = checked
        self._apply_theme()

    def _copy_text(self, text: str, label: str) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None and text.strip():
            clipboard.setText(text, QClipboard.Mode.Clipboard)
            self.statusBar().showMessage(f"Copied {label} to clipboard.", 2500)

    def _on_open_dialog(self) -> None:
        start_dir = (
            str(self.playlist[self.current_index].parent)
            if 0 <= self.current_index < len(self.playlist)
            else str(Path.home())
        )
        file_str, _ = QFileDialog.getOpenFileName(
            self,
            "Open Image",
            start_dir,
            "Images (*.png *.jpg *.jpeg *.webp);;All Files (*.*)",
        )
        if file_str:
            self.load_directory_and_file(Path(file_str))

    def load_directory_and_file(self, target_file: Path) -> None:
        resolved = target_file.resolve()
        self.playlist = scan_directory_images(resolved)

        self.file_combo.blockSignals(True)
        self.file_combo.clear()
        for p in self.playlist:
            self.file_combo.addItem(p.name, str(p))
        self.file_combo.blockSignals(False)

        try:
            idx = self.playlist.index(resolved)
        except ValueError: 
            self.playlist = [resolved]
            self.file_combo.blockSignals(True)
            self.file_combo.clear()
            self.file_combo.addItem(resolved.name, str(resolved))
            self.file_combo.blockSignals(False)
            idx = 0

        self._select_index(idx)

    def rescan_directory(self) -> None:
        if not (0 <= self.current_index < len(self.playlist)):
            return
        current_path = self.playlist[self.current_index]
        self.load_directory_and_file(current_path)
        self.statusBar().showMessage(
            f"Rescanned folder: {len(self.playlist)} image(s) found.", 2500
        )

    def _on_combo_changed(self, index: int) -> None:
        if 0 <= index < len(self.playlist):
            self._select_index(index)

    def prev_image(self) -> None:
        if self.current_index > 0:
            self._select_index(self.current_index - 1)

    def dragEnterEvent(self, e): 
        in_data:QMimeData =  e.mimeData() 
        if in_data.hasUrls():
            for url in in_data.urls():
                if url.isLocalFile():
                    e.acceptProposedAction()
                    return
        e.ignore()

    
    def dropEvent(self, e):
        in_data:QMimeData =  e.mimeData() 
        if in_data.hasUrls():
            for url in in_data.urls():
                if url.isLocalFile():
                    initial_file = Path(url.toLocalFile())
                    self.load_directory_and_file(initial_file)
                    self.raise_()
                    self.activateWindow()
                    self.setFocus(Qt.FocusReason.OtherFocusReason)
                    return


    def next_image(self) -> None:
        if 0 <= self.current_index < len(self.playlist) - 1:
            self._select_index(self.current_index + 1)

    def _update_nav_controls(self) -> None:
        total = len(self.playlist)
        has_current = 0 <= self.current_index < total
        self.btn_prev.setEnabled(has_current and self.current_index > 0)
        self.btn_next.setEnabled(has_current and self.current_index < total - 1)
        self.btn_rescan.setEnabled(has_current)
        self.file_combo.setEnabled(total > 0)
        self.lbl_counter.setText(
            f"{self.current_index + 1} / {total}" if has_current else "0 / 0"
        )

    def _select_index(self, index: int) -> None:
        self.current_index = index
        path = self.playlist[index]

        self.file_combo.blockSignals(True)
        self.file_combo.setCurrentIndex(index)
        self.file_combo.blockSignals(False)
        self._update_nav_controls()
 
        self._load_preview(path)
        self._load_metadata(path)

    def _load_preview(self, path: Path) -> None:
        try:
            with Image.open(path) as img:
                w, h = img.size
                fmt = img.format or path.suffix.lstrip(".").upper()
                size_kb = path.stat().st_size / 1024
                pixmap = pil_to_pixmap(img, QSize(360, 360))
                self.lbl_preview.setPixmap(pixmap)
                self.lbl_img_meta.setText(f"{w} × {h} px  •  {fmt}  •  {size_kb:.1f} KB")
        except Exception as exc:
            self.lbl_preview.setPixmap(QPixmap())
            self.lbl_preview.setText(f"Could not render preview:\n{exc}")
            self.lbl_img_meta.setText("")

    def _load_metadata(self, path: Path) -> None:
        raw_meta = read_metadata(path)
        fallback_raw = {}

        if isinstance(raw_meta, dict):
            if raw_meta.get("tool","jade").lower()=="comfyui":
                props,fallback_raw = extract_prompts_from_ksamplers(raw_meta)
            else:
                props = parse_jade_dict(raw_meta)
            
            if not fallback_raw:
                fallback_raw = json.dumps(raw_meta, indent=2)

        else:
            props = parse_prompt_text(raw_meta)
            fallback_raw = props


        if props:
            pos = props.get("Positive prompt", "")
            neg = props.get("Negative prompt", "")
            others_props = format_other_props(props, {"Positive prompt", "Negative prompt"})
            populated= self._populate_fallback_nodes(fallback_raw, summery=others_props)
            self.pos_box.setPlainText(pos)
            self.neg_box.setPlainText(neg) 
            if not populated:
                self.param_box.setPlainText(others_props or str(fallback_raw)) 
        else:
            populated= self._populate_fallback_nodes(fallback_raw)
            self.pos_box.setPlainText("")
            self.neg_box.setPlainText("")
            if not populated:
                self.param_box.setPlainText(str(fallback_raw))



        self.statusBar().showMessage(str(path))

    def _on_enable_context_menu(self) -> None:
        ok, msg = add_context_menu()
        self.statusBar().showMessage(msg, 4000)

    def _on_disable_context_menu(self) -> None:
        ok, msg = remove_context_menu()
        self.statusBar().showMessage(msg, 4000)


def _hide_console_on_windows() -> None:
    if sys.platform == "win32" and not DEV_MODE:
        try:
            hwnd = ctypes.windll.kernel32.GetConsoleWindow()
            if hwnd:
                ctypes.windll.user32.ShowWindow(hwnd, 0)
        except Exception:
            pass


def main() -> int:
    _hide_console_on_windows()
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME) 
    app.setApplicationVersion(APP_VERSION)

    initial_file: Path | None = None
    if len(sys.argv) > 1:
        candidate = Path(sys.argv[1])
        if candidate.exists():
            initial_file = candidate

    window = PromptReaderWindow(initial_file=initial_file)
    window.setAcceptDrops(True) 
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())