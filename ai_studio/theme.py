"""Desktop palette and widget styling."""

STYLE = """
* { font-family: "Segoe UI", "Inter", sans-serif; font-size: 13px; }
QMainWindow, QWidget#workspace { background: #11141b; color: #edf0f7; }
QWidget { color: #e6e9f2; }
QMenuBar, QMenu { background: #191d27; color: #e6e9f2; }
QMenuBar::item:selected, QMenu::item:selected { background: #313852; }
QMenu { border: 1px solid #333a4d; padding: 4px; }
QFrame#header { background: #161a24; border-bottom: 1px solid #2b3040; }
QFrame#panel { background: #191d27; border: 1px solid #292f40; border-radius: 12px; }
QFrame#screen { background: #090b10; border: 1px solid #292f40; border-radius: 8px; }
QLabel#logo { color: #a9adff; font-size: 21px; font-weight: 750; letter-spacing: 1px; }
QLabel#projectName { color: #e9ebf3; font-size: 14px; font-weight: 650; }
QLabel#section { color: #f3f4f8; font-size: 16px; font-weight: 650; }
QLabel#meta, QLabel#hint { color: #9ba5bd; }
QLabel#time { color: #aeb8d2; font-family: "Cascadia Mono", "Consolas", monospace; font-size: 12px; }
QLabel#empty { color: #a6adc1; font-size: 14px; }
QPushButton, QToolButton {
    background: #252b3c; color: #edf0f9; border: 1px solid #353d53; border-radius: 6px;
    padding: 7px 11px; font-weight: 600;
}
QPushButton:hover, QToolButton:hover { background: #303852; border-color: #535e7c; }
QPushButton:pressed, QToolButton:pressed { background: #1a2031; }
QPushButton:checked { color: #c9cbff; background: #343653; border-color: #666caa; }
QPushButton:disabled, QToolButton:disabled { background: #1b2030; color: #6e7890; border-color: #283043; }
QPushButton[primary="true"] { background: #a5a8ff; color: #14182a; border-color: #b3b6ff; }
QPushButton[primary="true"]:hover { background: #bfc1ff; }
QPushButton[primary="true"]:pressed { background: #9296ff; }
QPushButton[primary="true"]:disabled { background: #545779; color: #262943; border-color: #5d6185; }
QComboBox, QLineEdit, QTextEdit, QSpinBox, QDoubleSpinBox {
    background: #121621; color: #f1f2f8; border: 1px solid #343c51; border-radius: 6px;
    padding: 5px 7px; selection-background-color: #626cbc;
}
QLineEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {
    border-color: #969bfc;
}
QComboBox QAbstractItemView { background: #202638; color: #f1f2f8; selection-background-color: #414975; }
QTextEdit#notes { background: #131723; color: #9ba7c0; border-color: #292f40; }
QListWidget { background: #121621; border: 1px solid #2d3447; border-radius: 7px; outline: none; }
QListWidget::item { border-bottom: 1px solid #22283a; padding: 7px; }
QListWidget::item:hover { background: #232b40; }
QListWidget::item:selected { background: #333859; color: #f4f5ff; }
QTabWidget::pane { border: 1px solid #2b3347; border-radius: 7px; padding-top: 4px; }
QTabBar::tab { background: #171c29; color: #a7b0c8; padding: 7px 11px; margin-right: 3px; }
QTabBar::tab:selected { background: #2a3048; color: #f0f1ff; }
QScrollArea { background: transparent; border: none; }
QScrollBar:vertical { background: #171a25; width: 9px; margin: 0; }
QScrollBar:horizontal { background: #171a25; height: 9px; margin: 0; }
QScrollBar::handle { background: #414a64; min-width: 22px; min-height: 22px; border-radius: 4px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QSlider::groove:horizontal { background: #353d55; height: 4px; border-radius: 2px; }
QSlider::handle:horizontal { background: #acaeff; width: 11px; margin: -4px 0; border-radius: 5px; }
QProgressBar { background: #23293b; border: none; border-radius: 3px; }
QProgressBar::chunk { background: #a1a6fc; border-radius: 3px; }
QSplitter::handle { background: #11141b; }
QStatusBar, QDialog, QMessageBox, QFileDialog { background: #191d27; color: #e2e6f2; }
QToolTip { background: #272e43; color: #fff; border: 1px solid #505a78; }
"""
