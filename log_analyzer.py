import tkinter as tk
from tkinter import ttk, scrolledtext, messagebox, filedialog
import threading
import os
import sys
import re
import zipfile
import gzip
import tarfile
import tempfile
import urllib.request
import urllib.parse
from collections import defaultdict, Counter

try:
    from tkinterdnd2 import TkinterDnD, DND_FILES
    HAS_DND = True
except ImportError:
    HAS_DND = False

# ── 规则：Unity 日志解析 ──────────────────────────────────────
LEVEL_PATTERNS = [
    (re.compile(r'(EXCEPTION|Exception)\b'),                         'exception'),
    (re.compile(r'\[ERROR\]|Error\b(?!Format)', re.I),               'error'),
    (re.compile(r'\[WARN\]|\[WARNING\]|\bWarning\b', re.I),          'warning'),
    (re.compile(r'\[INFO\]'),                                         'info'),
]

STACK_LINE  = re.compile(r'^\s+at\s+(.+)\s+\[0x[0-9a-f]+\]')
STACK_LINE2 = re.compile(r'^\s+at\s+(.+)\(')
FILE_LINE   = re.compile(r'\(at (.+\.cs):(\d+)\)')
UNITY_TS    = re.compile(r'^(\d{2}:\d{2}:\d{2}\.\d+)')

# ── 网络/超时 特征规则 ─────────────────────────────────────────
NET_PATTERNS = [
    # 必须是真正的"超时"事件，而不是字段名如 timeoutSec / _timeout
    (re.compile(r'\btimed?\s*out\b|\btimeout\s+(error|expired|occurred|exception)\b', re.I), 'timeout',      '请求超时'),
    (re.compile(r'\bconnect(ion)?\s*(refused|reset|abort|fail)',  re.I), 'conn_fail',    '连接失败'),
    (re.compile(r'\bnetwork\s*(unreachable|error|fail)',          re.I), 'net_error',    '网络不可达'),
    (re.compile(r'\b(socket|tcp)\s*(error|exception|close)',      re.I), 'socket_error', 'Socket 错误'),
    (re.compile(r'\bhttp\s*(error|fail|4\d\d|5\d\d)',             re.I), 'http_error',   'HTTP 错误'),
    (re.compile(r'\b(4\d\d|5\d\d)\b.*\b(error|fail)\b',          re.I), 'http_error',   'HTTP 错误'),
    (re.compile(r'\bdns\s*(fail|error|resolve)',                  re.I), 'dns_error',    'DNS 解析失败'),
    (re.compile(r'\bssl\b.*(error|fail|invalid|expired)|\b(certificate).*(error|fail|invalid|expired|revoked)|\bhandshake.*(fail|error|timeout)', re.I), 'ssl_error', 'SSL/证书错误'),
    (re.compile(r'\bno\s*(route|internet|connection)\b',         re.I), 'no_net',       '无网络'),
    (re.compile(r'\brequest\s*(fail|error|cancel)',               re.I), 'req_fail',     '请求失败'),
    (re.compile(r'UnityWebRequest.*error',                       re.I), 'unity_web',    'UnityWebRequest 错误'),
    (re.compile(r'\bwww\.(error|isNetworkError)',                 re.I), 'unity_web',    'UnityWebRequest 错误'),
]

NET_TYPE_LABELS = {
    'timeout':      '超时',
    'conn_fail':    '连接失败',
    'net_error':    '网络错误',
    'socket_error': 'Socket',
    'http_error':   'HTTP错误',
    'dns_error':    'DNS',
    'ssl_error':    'SSL',
    'no_net':       '无网络',
    'req_fail':     '请求失败',
    'unity_web':    'UnityWeb',
}

NET_TYPE_COLORS = {
    'timeout':      '#ff9800',
    'conn_fail':    '#f44336',
    'net_error':    '#f44336',
    'socket_error': '#e91e63',
    'http_error':   '#ff5722',
    'dns_error':    '#9c27b0',
    'ssl_error':    '#9c27b0',
    'no_net':       '#f44336',
    'req_fail':     '#ff9800',
    'unity_web':    '#ff5722',
}

def _classify(line):
    for pat, level in LEVEL_PATTERNS:
        if pat.search(line):
            return level
    return None


_NET_SUCCESS = re.compile(r'\b(httpCode|statusCode|code)[,=:\s]+200\b|errorType[,=:\s]*Success', re.I)

def _classify_net(line):
    # 明确成功的网络日志不算网络错误
    if _NET_SUCCESS.search(line):
        return None
    for pat, net_type, _ in NET_PATTERNS:
        if pat.search(line):
            return net_type
    return None


def parse_log(text):
    """
    返回 (entries, stats)
    entries: list of dict {level, message, stack, timestamp, files, net_type}
    stats:   dict {total, by_level, top_errors, top_files, net_summary}
    """
    lines = text.splitlines()
    entries = []
    cur = None

    for lineno, raw in enumerate(lines, 1):
        line = raw.rstrip()
        ts_m = UNITY_TS.match(line)
        timestamp = ts_m.group(1) if ts_m else ""

        level = _classify(line)
        net_type = _classify_net(line)

        # 网络问题但没被 LEVEL_PATTERNS 命中，强制归 error
        if net_type and not level:
            level = 'error'

        # 新条目
        if level:
            if cur:
                entries.append(cur)
            cur = dict(level=level, message=line, stack=[],
                       timestamp=timestamp, files=[], net_type=net_type,
                       lineno=lineno)
            fm = FILE_LINE.search(line)
            if fm:
                cur['files'].append((fm.group(1), fm.group(2)))
            continue

        # 属于当前条目的调用栈
        if cur:
            # 调用栈行也检查网络特征（有时错误描述在栈里）
            if cur['net_type'] is None:
                cur['net_type'] = _classify_net(line)
            sm = STACK_LINE.match(line) or STACK_LINE2.match(line)
            fm = FILE_LINE.search(line)
            if sm or fm or (line.startswith(' ') and cur['stack'] is not None):
                cur['stack'].append(line)
                if fm:
                    cur['files'].append((fm.group(1), fm.group(2)))

    if cur:
        entries.append(cur)

    # 统计
    by_level = Counter(e['level'] for e in entries)
    msg_counter = Counter(e['message'][:120] for e in entries)
    file_counter = Counter()
    for e in entries:
        for f, _ in e['files']:
            file_counter[os.path.basename(f)] += 1

    net_counter = Counter(e['net_type'] for e in entries if e['net_type'])

    stats = dict(
        total=len(entries),
        by_level=by_level,
        top_errors=msg_counter.most_common(10),
        top_files=file_counter.most_common(10),
        net_summary=net_counter,
    )
    return entries, stats


def extract_text_from_archive(path):
    """解压 zip/gz/tar.gz，返回所有 .txt/.log 文件内容拼接"""
    texts = []
    name = path.lower()
    try:
        if name.endswith('.zip'):
            with zipfile.ZipFile(path) as zf:
                for info in zf.infolist():
                    if info.filename.endswith(('.txt', '.log')):
                        texts.append(zf.read(info.filename).decode('utf-8', errors='replace'))
        elif name.endswith('.tar.gz') or name.endswith('.tgz'):
            with tarfile.open(path, 'r:gz') as tf:
                for m in tf.getmembers():
                    if m.name.endswith(('.txt', '.log')):
                        f = tf.extractfile(m)
                        if f:
                            texts.append(f.read().decode('utf-8', errors='replace'))
        elif name.endswith('.gz'):
            with gzip.open(path, 'rt', encoding='utf-8', errors='replace') as f:
                texts.append(f.read())
    except Exception as e:
        texts.append(f"[解压失败] {e}")
    return '\n'.join(texts)


# ── UI ───────────────────────────────────────────────────────
LEVEL_COLORS = {
    'exception': '#ff5252',
    'error':     '#f0a500',
    'warning':   '#ffeb3b',
    'info':      '#4fc3f7',
}
LEVEL_LABELS = {
    'exception': 'EXCEPTION',
    'error':     'ERROR',
    'warning':   'WARNING',
    'info':      'INFO',
}

BG       = '#1e1e1e'
PANEL_BG = '#252526'
ACCENT   = '#007acc'
FG       = '#cccccc'
FG2      = '#888888'

# 配置文件路径（exe 同级目录）
if getattr(sys, 'frozen', False):
    _BASE_DIR = os.path.dirname(sys.executable)
else:
    _BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_CONFIG_FILE = os.path.join(_BASE_DIR, 'log_analyzer_config.json')

def _load_config():
    try:
        import json
        with open(_CONFIG_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}

def _save_config(data):
    try:
        import json
        cfg = _load_config()
        cfg.update(data)
        with open(_CONFIG_FILE, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


class LogAnalyzerApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Log Analyzer")
        self.root.geometry("1200x750")
        self.root.configure(bg=BG)
        self.root.resizable(True, True)

        self.entries = []
        self.filtered = []
        self._cur_file_path = None
        self._open_text_path = None
        cfg = _load_config()
        self._custom_editor = tk.StringVar(value=cfg.get('custom_editor', ''))
        self._custom_editor.trace_add('write', lambda *_: _save_config({'custom_editor': self._custom_editor.get()}))
        self._build_ui()

    # ── UI 构建 ──────────────────────────────────────────────

    def _build_ui(self):
        # 标题栏
        bar = tk.Frame(self.root, bg=ACCENT, height=40)
        bar.pack(fill=tk.X)
        bar.pack_propagate(False)
        tk.Label(bar, text="  Log Analyzer", bg=ACCENT, fg='white',
                 font=('Segoe UI', 12, 'bold')).pack(side=tk.LEFT, pady=8)

        # 主体
        body = tk.Frame(self.root, bg=BG)
        body.pack(fill=tk.BOTH, expand=True, padx=10, pady=8)

        # 左侧控制面板
        left = tk.Frame(body, bg=PANEL_BG, width=300)
        left.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 8))
        left.pack_propagate(False)
        self._build_left(left)

        # 右侧内容区
        right = tk.Frame(body, bg=BG)
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._build_right(right)

        # 状态栏
        self.status_var = tk.StringVar(value="就绪 — 拖入日志文件或粘贴下载链接")
        tk.Label(self.root, textvariable=self.status_var, bg=ACCENT,
                 fg='white', anchor='w', font=('Segoe UI', 9),
                 padx=10).pack(fill=tk.X, side=tk.BOTTOM)

    def _build_left(self, parent):
        # ── 拖拽 / 选择文件 ──
        tk.Label(parent, text="日志来源", bg=PANEL_BG, fg=FG,
                 font=('Segoe UI', 10, 'bold')).pack(anchor='w', padx=10, pady=(10, 4))

        # 拖拽区
        drop_frame = tk.Frame(parent, bg='#2d2d2d', height=70,
                              highlightthickness=1, highlightbackground='#555')
        drop_frame.pack(fill=tk.X, padx=10, pady=(0, 6))
        drop_frame.pack_propagate(False)
        drop_lbl = tk.Label(drop_frame,
                            text="拖入 .txt / .log / .zip / .gz 文件",
                            bg='#2d2d2d', fg=FG2, font=('Segoe UI', 9),
                            wraplength=240, justify='center')
        drop_lbl.place(relx=0.5, rely=0.5, anchor='center')

        if HAS_DND:
            drop_frame.drop_target_register(DND_FILES)
            drop_frame.dnd_bind('<<Drop>>', self._on_drop)
            drop_lbl.drop_target_register(DND_FILES)
            drop_lbl.dnd_bind('<<Drop>>', self._on_drop)
        else:
            drop_lbl.config(text="(拖拽不可用，请用下方按钮选择文件)", fg='#666')

        tk.Button(parent, text="选择文件", bg='#3a3a3a', fg=FG,
                  relief=tk.FLAT, cursor='hand2',
                  command=self._pick_file).pack(fill=tk.X, padx=10, pady=(0, 4))

        self.open_folder_btn = tk.Button(parent, text="打开所在文件夹", bg='#3a3a3a', fg=FG2,
                  relief=tk.FLAT, cursor='hand2', state=tk.DISABLED,
                  command=self._open_folder)
        self.open_folder_btn.pack(fill=tk.X, padx=10, pady=(0, 10))

        ttk.Separator(parent, orient='horizontal').pack(fill=tk.X, padx=10, pady=4)

        # ── 外部编辑器 ──
        tk.Label(parent, text="打开工具", bg=PANEL_BG, fg=FG,
                 font=('Segoe UI', 10, 'bold')).pack(anchor='w', padx=10, pady=(6, 4))

        editor_row = tk.Frame(parent, bg=PANEL_BG)
        editor_row.pack(fill=tk.X, padx=10, pady=(0, 4))
        editor_entry = tk.Entry(editor_row, textvariable=self._custom_editor,
                                bg='#3a3a3a', fg=FG, insertbackground='white',
                                relief=tk.FLAT, font=('Segoe UI', 8))
        editor_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        tk.Button(editor_row, text="…", bg='#3a3a3a', fg=FG, relief=tk.FLAT,
                  cursor='hand2', width=3,
                  command=self._pick_editor).pack(side=tk.LEFT, padx=(4, 0))

        ttk.Separator(parent, orient='horizontal').pack(fill=tk.X, padx=10, pady=4)

        # ── 联网下载 ──
        tk.Label(parent, text="下载链接", bg=PANEL_BG, fg=FG,
                 font=('Segoe UI', 10, 'bold')).pack(anchor='w', padx=10, pady=(6, 4))

        self.url_var = tk.StringVar()
        url_entry = tk.Entry(parent, textvariable=self.url_var,
                             bg='#3a3a3a', fg=FG, insertbackground='white',
                             relief=tk.FLAT, font=('Segoe UI', 9))
        url_entry.pack(fill=tk.X, padx=10, pady=(0, 4))
        url_entry.bind('<Return>', lambda e: self._download_log())

        self.dl_btn = tk.Button(parent, text="下载并分析", bg=ACCENT, fg='white',
                                relief=tk.FLAT, cursor='hand2',
                                command=self._download_log)
        self.dl_btn.pack(fill=tk.X, padx=10, pady=(0, 10))

        ttk.Separator(parent, orient='horizontal').pack(fill=tk.X, padx=10, pady=4)

        # ── 过滤器 ──
        tk.Label(parent, text="过滤级别", bg=PANEL_BG, fg=FG,
                 font=('Segoe UI', 10, 'bold')).pack(anchor='w', padx=10, pady=(6, 4))

        self.filter_vars = {}
        for level, color in LEVEL_COLORS.items():
            var = tk.BooleanVar(value=True)
            self.filter_vars[level] = var
            cb = tk.Checkbutton(parent, text=LEVEL_LABELS[level], variable=var,
                                bg=PANEL_BG, fg=color, activebackground=PANEL_BG,
                                selectcolor='#3a3a3a', relief=tk.FLAT,
                                font=('Consolas', 9, 'bold'),
                                command=self._apply_filter)
            cb.pack(anchor='w', padx=14)

        ttk.Separator(parent, orient='horizontal').pack(fill=tk.X, padx=10, pady=6)

        # ── 网络过滤 ──
        tk.Label(parent, text="网络 / 超时", bg=PANEL_BG, fg=FG,
                 font=('Segoe UI', 10, 'bold')).pack(anchor='w', padx=10, pady=(0, 4))

        self.net_only_var = tk.BooleanVar(value=False)
        tk.Checkbutton(parent, text="只看网络/超时问题", variable=self.net_only_var,
                       bg=PANEL_BG, fg='#ff9800', activebackground=PANEL_BG,
                       selectcolor='#3a3a3a', relief=tk.FLAT,
                       font=('Segoe UI', 9), command=self._apply_filter
                       ).pack(anchor='w', padx=14)

        ttk.Separator(parent, orient='horizontal').pack(fill=tk.X, padx=10, pady=6)

        # ── 统计面板 ──
        tk.Label(parent, text="统计", bg=PANEL_BG, fg=FG,
                 font=('Segoe UI', 10, 'bold')).pack(anchor='w', padx=10, pady=(0, 4))

        self.stats_text = tk.Text(parent, bg=PANEL_BG, fg=FG2,
                                  font=('Consolas', 8), relief=tk.FLAT,
                                  height=12, state=tk.DISABLED)
        self.stats_text.pack(fill=tk.X, padx=10)

    def _build_right(self, parent):
        # 搜索栏
        search_bar = tk.Frame(parent, bg=BG)
        search_bar.pack(fill=tk.X, pady=(0, 6))

        tk.Label(search_bar, text="搜索:", bg=BG, fg=FG,
                 font=('Segoe UI', 9)).pack(side=tk.LEFT, padx=(0, 4))
        self.search_var = tk.StringVar()
        self.search_var.trace_add('write', lambda *a: self._apply_filter())
        search_entry = tk.Entry(search_bar, textvariable=self.search_var,
                                bg='#3a3a3a', fg=FG, insertbackground='white',
                                relief=tk.FLAT, font=('Segoe UI', 9), width=30)
        search_entry.pack(side=tk.LEFT, padx=(0, 10))

        self.count_var = tk.StringVar(value="共 0 条")
        tk.Label(search_bar, textvariable=self.count_var, bg=BG, fg=FG2,
                 font=('Segoe UI', 9)).pack(side=tk.LEFT)

        tk.Button(search_bar, text="清空", bg='#3a3a3a', fg=FG,
                  relief=tk.FLAT, cursor='hand2',
                  command=self._clear).pack(side=tk.RIGHT)

        # 日志列表（上）+ 详情（下）分割
        paned = tk.PanedWindow(parent, orient=tk.VERTICAL, bg=BG,
                               sashwidth=6, sashrelief=tk.RAISED, sashpad=2)
        paned.pack(fill=tk.BOTH, expand=True)
        self._paned = paned

        # 日志列表
        list_frame = tk.Frame(paned, bg=BG)
        paned.add(list_frame, minsize=200, height=420)

        cols = ('lineno', 'level', 'time', 'message')
        self.tree = ttk.Treeview(list_frame, columns=cols, show='headings',
                                 selectmode='browse')
        self.tree.heading('lineno',  text='行号',   anchor='e')
        self.tree.heading('level',   text='级别',   anchor='w')
        self.tree.heading('time',    text='时间',   anchor='w')
        self.tree.heading('message', text='信息',   anchor='w')
        self.tree.column('lineno',  width=55,  stretch=False, anchor='e')
        self.tree.column('level',   width=90,  stretch=False)
        self.tree.column('time',    width=100, stretch=False)
        self.tree.column('message', width=600)

        # 颜色标签 — 级别
        for level, color in LEVEL_COLORS.items():
            self.tree.tag_configure(level, foreground=color)
        # 颜色标签 — 网络类型
        for net_type, color in NET_TYPE_COLORS.items():
            self.tree.tag_configure('net_' + net_type, foreground=color)

        vsb = ttk.Scrollbar(list_frame, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.bind('<<TreeviewSelect>>', self._on_select)
        self.tree.bind('<Double-1>', self._on_double_click)

        # 详情 + AI 按钮
        detail_frame = tk.Frame(paned, bg=BG)
        paned.add(detail_frame, minsize=160, height=220)

        detail_hdr = tk.Frame(detail_frame, bg=BG)
        detail_hdr.pack(fill=tk.X, pady=(4, 2))
        tk.Label(detail_hdr, text="详情 / 调用栈", bg=BG, fg=FG,
                 font=('Segoe UI', 9, 'bold')).pack(side=tk.LEFT)
        self.ai_btn = tk.Button(detail_hdr, text="✦ AI 分析这条错误",
                                bg='#3a3a3a', fg='#4fc3f7',
                                relief=tk.FLAT, cursor='hand2',
                                command=self._ai_analyze_selected,
                                state=tk.DISABLED)
        self.ai_btn.pack(side=tk.RIGHT)

        self.detail_text = scrolledtext.ScrolledText(
            detail_frame, bg='#1e1e2e', fg=FG,
            font=('Consolas', 9), relief=tk.FLAT, height=10)
        self.detail_text.pack(fill=tk.BOTH, expand=True)
        self.detail_text.tag_config('stack', foreground='#888888')
        self.detail_text.tag_config('file',  foreground='#4fc3f7')
        self.detail_text.tag_config('ai',    foreground='#c3e88d')
        self.detail_text.tag_config('err',   foreground='#f44336')

        # 样式
        style = ttk.Style()
        style.theme_use('default')
        style.configure('Treeview', background='#1e1e2e', foreground=FG,
                        fieldbackground='#1e1e2e', rowheight=22,
                        font=('Consolas', 9))
        style.configure('Treeview.Heading', background='#252526',
                        foreground=FG, relief='flat')
        style.map('Treeview', background=[('selected', '#094771')])

    # ── 文件输入 ──────────────────────────────────────────────

    def _on_drop(self, event):
        # tkdnd 返回的路径可能带大括号（多文件）
        raw = event.data.strip()
        paths = re.findall(r'\{([^}]+)\}|(\S+)', raw)
        paths = [a or b for a, b in paths]
        if paths:
            self._load_path(paths[0])

    def _pick_file(self):
        path = filedialog.askopenfilename(
            filetypes=[
                ("日志文件", "*.txt *.log *.zip *.gz *.tgz *.tar.gz"),
                ("All files", "*.*"),
            ]
        )
        if path:
            self._load_path(path)

    def _on_double_click(self, _):
        if not self._cur_file_path:
            return
        import subprocess, shutil

        # 取选中行的行号
        sel = self.tree.selection()
        lineno = None
        if sel:
            idx = int(sel[0])
            lineno = self.filtered[idx].get('lineno')

        path = os.path.abspath(self._cur_file_path)
        name_lower = path.lower()
        if name_lower.endswith(('.zip', '.gz', '.tgz', '.tar.gz')):
            if not self._open_text_path or not os.path.exists(self._open_text_path):
                text = extract_text_from_archive(path)
                tmp = tempfile.NamedTemporaryFile(delete=False, suffix='.log', mode='w',
                                                  encoding='utf-8', errors='replace',
                                                  newline='')
                tmp.write(text.replace('\r\n', '\n').replace('\r', '\n'))
                tmp.close()
                self._open_text_path = tmp.name
            open_path = self._open_text_path
        else:
            open_path = path

        self._open_with_line(open_path, lineno)

    def _pick_editor(self):
        exe = filedialog.askopenfilename(
            title="选择文本编辑器",
            filetypes=[("可执行文件", "*.exe"), ("All files", "*.*")]
        )
        if exe:
            self._custom_editor.set(exe)

    def _open_with_line(self, path, lineno):
        import subprocess, shutil

        def _is_npp(exe):
            b = os.path.basename(exe).lower()
            return 'notepad' in b or 'npp' in b
        def _is_vscode(exe): return 'code' in os.path.basename(exe).lower()

        def _launch(exe, path, lineno):
            if _is_npp(exe):
                # Notepad++ / Notepad-- 跳行：-n行号 必须在文件路径前面
                if lineno:
                    args = [exe, f'-n{lineno}', path]
                else:
                    args = [exe, path]
            elif _is_vscode(exe):
                args = [exe, '--goto', f'{path}:{lineno}'] if lineno else [exe, path]
            else:
                args = [exe, path]
            subprocess.Popen(args)

        # 0. 用户指定的自定义编辑器
        custom = self._custom_editor.get().strip()
        if custom and os.path.exists(custom):
            _launch(custom, path, lineno)
            return

        # 1. Notepad++（常见安装路径 + PATH）
        npp_candidates = [
            r'C:\Program Files\Notepad++\notepad++.exe',
            r'C:\Program Files (x86)\Notepad++\notepad++.exe',
        ]
        npp_in_path = shutil.which('notepad++')
        if npp_in_path:
            npp_candidates.insert(0, npp_in_path)
        for npp in npp_candidates:
            if os.path.exists(npp):
                _launch(npp, path, lineno)
                return

        # 2. VS Code
        code = shutil.which('code')
        if code:
            _launch(code, path, lineno)
            return

        # 3. 降级：系统默认编辑器，无法跳行
        subprocess.Popen(['cmd', '/c', 'start', '', path])

    def _open_folder(self):
        if self._cur_file_path:
            folder = os.path.dirname(os.path.abspath(self._cur_file_path))
            import subprocess
            subprocess.Popen(f'explorer /select,"{os.path.abspath(self._cur_file_path)}"')

    def _load_path(self, path):
        self._cur_file_path = path
        self._open_text_path = None   # 新文件，清除旧缓存
        self.open_folder_btn.config(state=tk.NORMAL, fg=FG)
        self._set_status(f"正在读取: {os.path.basename(path)}")
        threading.Thread(target=self._do_load_path, args=(path,), daemon=True).start()

    def _do_load_path(self, path):
        try:
            name = path.lower()
            if name.endswith(('.zip', '.gz', '.tgz', '.tar.gz')):
                text = extract_text_from_archive(path)
            else:
                with open(path, 'r', encoding='utf-8', errors='replace') as f:
                    text = f.read()
            self.root.after(0, lambda: self._process_text(text, os.path.basename(path)))
        except Exception as e:
            self.root.after(0, lambda: self._set_status(f"读取失败: {e}"))

    # ── 联网下载 ──────────────────────────────────────────────

    def _download_log(self):
        url = self.url_var.get().strip()
        if not url:
            messagebox.showwarning("提示", "请输入下载链接")
            return
        self.dl_btn.config(state=tk.DISABLED, text="下载中...")
        self._set_status(f"正在下载...")
        threading.Thread(target=self._do_download, args=(url,), daemon=True).start()

    def _do_download(self, url):
        try:
            suffix = os.path.splitext(urllib.parse.urlparse(url).path)[-1] or '.log'
            name = os.path.basename(urllib.parse.urlparse(url).path) or ('download' + suffix)

            # 保存到 exe 同级的 downloads 目录，方便打开文件夹
            if getattr(sys, 'frozen', False):
                base_dir = os.path.dirname(sys.executable)
            else:
                base_dir = os.path.dirname(os.path.abspath(__file__))
            dl_dir = os.path.join(base_dir, 'downloads')
            os.makedirs(dl_dir, exist_ok=True)
            save_path = os.path.join(dl_dir, name)

            def _progress(count, block, total):
                if total > 0:
                    pct = min(100, int(count * block * 100 / total))
                    self.root.after(0, lambda p=pct: self._set_status(f"下载中 {p}%..."))

            urllib.request.urlretrieve(url, save_path, _progress)

            name_lower = name.lower()
            if name_lower.endswith(('.zip', '.gz', '.tgz', '.tar.gz')):
                self.root.after(0, lambda: self._set_status("正在解压..."))
                # 解压到同目录，文件名去掉压缩后缀
                base_name = name
                for ext in ('.tar.gz', '.tgz', '.gz', '.zip'):
                    if name_lower.endswith(ext):
                        base_name = name[:-len(ext)]
                        break
                # 无扩展名时加 .log
                if '.' not in os.path.basename(base_name):
                    base_name += '.log'
                extract_path = os.path.join(dl_dir, base_name)
                # 有重名先删除
                if os.path.exists(extract_path):
                    os.remove(extract_path)
                text = extract_text_from_archive(save_path)
                with open(extract_path, 'w', encoding='utf-8', errors='replace', newline='') as f:
                    f.write(text.replace('\r\n', '\n').replace('\r', '\n'))
                final_path = extract_path
            else:
                with open(save_path, 'r', encoding='utf-8', errors='replace') as f:
                    text = f.read()
                final_path = save_path

            def _done(fp=final_path, t=text, n=name):
                self._cur_file_path = fp
                self._open_text_path = fp   # 解压后直接用，无需再缓存
                self.open_folder_btn.config(state=tk.NORMAL, fg=FG)
                self._process_text(t, n)
            self.root.after(0, _done)
        except Exception as e:
            self.root.after(0, lambda: messagebox.showerror("下载失败", str(e)))
            self.root.after(0, lambda: self._set_status("下载失败"))
        finally:
            self.root.after(0, lambda: self.dl_btn.config(state=tk.NORMAL, text="下载并分析"))

    # ── 解析 & 渲染 ───────────────────────────────────────────

    def _process_text(self, text, name):
        self._set_status(f"正在解析: {name} ...")
        entries, stats = parse_log(text)
        self.entries = entries
        self._update_stats(stats)
        self._apply_filter()
        self._set_status(f"已加载 {name} — 共 {stats['total']} 条记录")

    def _apply_filter(self, *_):
        keyword = self.search_var.get().lower()
        active = {lv for lv, v in self.filter_vars.items() if v.get()}
        net_only = self.net_only_var.get()
        self.filtered = [
            e for e in self.entries
            if e['level'] in active
            and (not keyword or keyword in e['message'].lower())
            and (not net_only or e['net_type'] is not None)
        ]
        self._render_list()

    def _render_list(self):
        self.tree.delete(*self.tree.get_children())
        for i, e in enumerate(self.filtered):
            msg = e['message'][:200].replace('\n', ' ')
            # 网络条目在级别列追加网络类型标签
            if e['net_type']:
                net_label = NET_TYPE_LABELS.get(e['net_type'], e['net_type'])
                level_col = f"{LEVEL_LABELS[e['level']]} [{net_label}]"
            else:
                level_col = LEVEL_LABELS[e['level']]
            tag = 'net_' + e['net_type'] if e['net_type'] else e['level']
            self.tree.insert('', 'end', iid=str(i),
                             values=(e.get('lineno', ''), level_col, e['timestamp'], msg),
                             tags=(tag,))
        self.count_var.set(f"共 {len(self.filtered)} 条")

    def _on_select(self, _):
        sel = self.tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        entry = self.filtered[idx]

        self.detail_text.config(state=tk.NORMAL)
        self.detail_text.delete(1.0, tk.END)
        self.detail_text.insert(tk.END, entry['message'] + '\n')
        for line in entry['stack']:
            fm = FILE_LINE.search(line)
            if fm:
                self.detail_text.insert(tk.END, line + '\n', 'file')
            else:
                self.detail_text.insert(tk.END, line + '\n', 'stack')
        self.detail_text.config(state=tk.DISABLED)
        self.ai_btn.config(state=tk.NORMAL)

    def _update_stats(self, stats):
        self.stats_text.config(state=tk.NORMAL)
        self.stats_text.delete(1.0, tk.END)
        lines = [f"总计: {stats['total']} 条\n"]
        for lv, cnt in stats['by_level'].most_common():
            lines.append(f"  {LEVEL_LABELS.get(lv, lv)}: {cnt}\n")

        net = stats.get('net_summary', {})
        if net:
            lines.append("\n─ 网络/超时问题 ─\n")
            for nt, cnt in net.most_common():
                label = NET_TYPE_LABELS.get(nt, nt)
                lines.append(f"  {label}: {cnt}\n")

        lines.append("\n高频错误 Top5:\n")
        for msg, cnt in stats['top_errors'][:5]:
            lines.append(f"  x{cnt} {msg[:50]}...\n")
        lines.append("\n问题文件 Top5:\n")
        for f, cnt in stats['top_files'][:5]:
            lines.append(f"  x{cnt} {f}\n")
        self.stats_text.insert(tk.END, ''.join(lines))
        self.stats_text.config(state=tk.DISABLED)

    # ── AI 分析 ───────────────────────────────────────────────

    def _ai_analyze_selected(self):
        sel = self.tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        entry = self.filtered[idx]
        self.ai_btn.config(state=tk.DISABLED, text="分析中...")
        threading.Thread(target=self._do_ai_analyze, args=(entry,), daemon=True).start()

    def _do_ai_analyze(self, entry):
        import subprocess
        stack_text = '\n'.join(entry['stack'])
        if entry.get('net_type'):
            net_label = NET_TYPE_LABELS.get(entry['net_type'], entry['net_type'])
            extra = (
                f"注意：这是一条【{net_label}】类型的网络错误，请额外分析：\n"
                "- 是客户端问题还是服务端问题？\n"
                "- 是否需要重试机制？当前代码有没有处理？\n"
                "- 有没有超时时间设置不合理的可能？\n\n"
            )
        else:
            extra = ""
        prompt = (
            "你是 Unity C# 专家，请分析以下运行时错误，用中文回答：\n"
            f"{extra}"
            "1. 这个错误的根本原因是什么？\n"
            "2. 最可能出错的代码位置在哪里？\n"
            "3. 给出修复建议。\n\n"
            f"错误信息:\n{entry['message']}\n\n"
            f"调用栈:\n{stack_text}\n"
        )
        try:
            proc = subprocess.Popen(
                ['claude', '--print'],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding='utf-8'
            )
            out, err = proc.communicate(input=prompt, timeout=60)
            result = out if out else err
        except subprocess.TimeoutExpired:
            result = "[超时] Claude 分析超时，请重试"
        except Exception as e:
            result = f"[错误] 调用 Claude 失败: {e}"

        def _show():
            self.detail_text.config(state=tk.NORMAL)
            self.detail_text.insert(tk.END, '\n── AI 分析 ──────────────────\n', 'ai')
            self.detail_text.insert(tk.END, result + '\n', 'ai')
            self.detail_text.config(state=tk.DISABLED)
            self.detail_text.see(tk.END)
            self.ai_btn.config(state=tk.NORMAL, text="✦ AI 分析这条错误")
        self.root.after(0, _show)

    # ── 工具 ──────────────────────────────────────────────────

    def _clear(self):
        self.entries.clear()
        self.filtered.clear()
        self.tree.delete(*self.tree.get_children())
        self.detail_text.config(state=tk.NORMAL)
        self.detail_text.delete(1.0, tk.END)
        self.detail_text.config(state=tk.DISABLED)
        self.stats_text.config(state=tk.NORMAL)
        self.stats_text.delete(1.0, tk.END)
        self.stats_text.config(state=tk.DISABLED)
        self.count_var.set("共 0 条")
        self._set_status("已清空")

    def _set_status(self, msg):
        self.root.after(0, lambda: self.status_var.set(msg))


# ── 入口 ──────────────────────────────────────────────────────
if __name__ == '__main__':
    if HAS_DND:
        root = TkinterDnD.Tk()
    else:
        root = tk.Tk()
    app = LogAnalyzerApp(root)
    root.mainloop()
