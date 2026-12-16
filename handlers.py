from __future__ import annotations

import asyncio
import difflib
import io
import json
import logging
import os
import random
import re
import threading
import time
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
    Update,
)
from telegram.error import BadRequest, NetworkError, TelegramError
from telegram.ext import CommandHandler, ContextTypes

import actions
import activity
import alert_stats
import alert_vision
import apps
import browser
import caps
import decision_engine
import documents
import health
import journal
import kalman
import learning
import momentum
import mouse
import outbox
import signal_chart
import signals
import statusloop
import taskrun
import natgas_hourly_trend as nth
from actions import ActionResult
from config import Config, load_config
from security import PendingStore, SecurityError, is_root_path, resolve_path
from settings import HISTORY_LIMIT, MAX_MESSAGE, POLL_WATCHDOG_SECONDS

logger = logging.getLogger(__name__)

HELP_TEXT = r"""SYSTEM ASSISTANT

Files and folders
/ls [path]              list a folder (default: current folder)
/cd <path>              change the working folder for this chat
/pwd                    show the working folder
/read <path>            show a text file
/write <path> <text>    create a file (asks first if it exists)
/append <path> <text>   append text to a file
/delete <path>          delete a file or folder (asks first)
/info <path>            show file or folder details
/finddoc <name>         find documents by name
/docopen <name>         open a found document
/doc <name> [page]      read a document part (next/prev to navigate)
/chartdecision [window] [HH:MM] screenshot chart + 2/3 point buy/sell suggestion (e.g. /win focus comet then /chartdecision comet 2026-10-30 21:05)

Web and system
/search <query>         DuckDuckGo search (aliases /s, /web)
/disk [path]            free/used space (default: every workspace drive)
/diskaudit [path]        audit drive: largest folders/files, recent growers, safe deletables
/sysinfo                machine details
/run <command>          run a shell command (asks first)

Applications and windows
/apps                   visible windows with pid and state
/win <max|min|restore|focus|left|right|top|bottom|center> <app>
                        e.g. /win max comet   /win left notepad
/open <app>             start an app, or focus it if already running
/close <app>            close an app window (asks approval)
/shot [window]          screenshot: full screen, one window, or "active"
/appmenu <app>          buttons: focus, max/min, snap L/R/top/bottom, center
                        (also: "options for notepad")
/reveal [path]          open a folder in Explorer, or select a file
                        (also: "open this folder in explorer")
/snap <left|right|top|bottom|center> <app>   snap a window to that half

Browser (Comet / Chrome / Edge)
/bstart [browser]       first time only: restart it with debugging (asks first)
/tabs                   list open tabs with title and url
/tab <n>                switch to tab number n
/bopen <url>            open a url in a new tab

Long commands
/learn /chartdecision /signalchart /alertvision /opportunity /task
                        one at a time: the bot says when one is already working
/kill                   stop the running long command (also /stop, /abort)

Mouse and remote control
/remote                 live desktop view + button panel (nav, click, scroll, keys)
/pos                    current mouse position (x y)
/move <x> <y>           move the cursor (also: window :: x y)
/nav <dir> [px]         move cursor up/down/left/right (default 50 px)
/click [window ::] [x y] [left|right|middle] [double]   (asks first)
/rclick [x y]           right click (asks first)
/dblclick [x y]         double click (asks first)
/scroll [up|down|±n] [x y]     mouse wheel scroll
/drag <x1> <y1> <x2> <y2>      drag between points (asks first)
/top                    jump to the top of the active window (Ctrl+Home)
/bottom                 jump to the bottom of the active window (Ctrl+End)
/find <text>            find text on the screen (OCR) and move the cursor to it;
                        if not visible: Ctrl+F in the active window
/typeon /typeoff        while ON: plain messages are typed into the active window
Coordinates given as <window> :: x y are relative to that window's
screenshot, e.g. /click comet :: 120 40
Word navigation (plain text, any app): "go to top", "go to lower scroll",
"find price action", "go to RSI"  -> OCRs the screen and moves the cursor
Move by coordinates: "go to 500 300", "go to 500,300", "500,300", or /move 500 300
(send /pos first to see coordinates)

Small talk: "hi", "how are you", "thanks", "tell me a joke", "who are you"
Follow-ups: "again" / "do it again" / "open it" / "what did you do"
(repeats or explains the last action from this chat)

Multi-step tasks:
  "maximize notepad then type hello"
  "focus comet; take a screenshot"
  risky steps (type/keys/close) ask once for the whole plan

Explorer reveal:
  /reveal [path]           open folder in Explorer, or select a file
  "open this folder in explorer"
  "reveal D:\\Projects\\notes.md"

Registry
/caps                   capability registry (capabilities.txt)
/status20 [off]         post status here every 20 minutes (off: /status20 off)
/restart                restart the assistant process
/keys <keys>            send keys to the active window (asks first);
                       friendly names work: enter, tab, esc, up, ctrl+s, alt+tab, f5
/sendtext <text>        send a long text string to the active window (asks first)
/clear                  select all and delete in the active window (asks first)
/restartpc              restart the computer (asks first)
/shutdownpc             shut down the computer (asks first)
/signalreview           today's 2-point / 3-point signal outcome report
/positions              active paper positions from CONSIDER recommendations
/alertvision [window] [YYYY-MM-DD]  vision check of the stored alert (TradingBuddy chart, else a fresh snapshot)
/alertreport [yesterday|today|date|last two days|last 7 days|this week]
                        each alert with its name, start time, close time,
                        points gained or not, plus the total P&L in rupees
                        (range = one section per day)
/alertstats [days]      which alert families work in our favour (2pt paper rate)
/edge [days|update]     candle conditions behind the winners (update = re-mine)
/opportunity [window]   snapshot the chart, vision names the trade now
send a chart photo      I read it and compare it with the newest stored alert
/signalchart [window] [YYYY-MM-DD]   did price follow that stored signal?
                        screenshots the chart and answers with a vision check
                        (e.g. /signalchart comet 2026-11-04)
/learn                  re-read the Learning folder (png/jpg snapshots, docx,
                        pptx, text) and save machine-checkable candle rules
                        (manual sync - files are never read on their own; the
                        bot posts one "run /learn" note when something is new)
/learn <file name>      reset and re-read just that one file (one at a time,
                        e.g. /learn 7.PNG - use it to retry failed files)
/lessons                list the learned rules and which file they came from
                        (matches post automatically as LEARNING MATCH - info only)
/ltrack                 paper score of those matches: 2/3/4pt targets vs the
                        1.5pt stop, per rule, so a rule can be judged useful
/ptrack                 paper score of the two-above-average candles alert:
                        1.5/2/2.5pt vs the 1.5pt stop, prime 19:00-19:55 first
/early                  is the early watch on right now? live price, the move
                        against the average body and what stops an alert
/journalsync            import the journal CSVs dropped in journal\inbox
                        (Google Forms or Grok chat exports; add "rebuild"
                        to wipe the DB and re-read done\ too)
/journal <words>        ask any question - searches the 5 forms
                        + Grok chats (alias /j; filler words ignored,
                        tap a result for full day)
/impact <words>         what happened around X (sleep, meals, dehydration):
                        mentions -> next state/energy -> what you did next
                        ('impact of X' inside /journal does the same)
/feel [low|high|<word>] past mood episodes: trigger -> fix -> resolved?
/jpat                   PATTERN RECOG entries by rating
/jday [YYYY-MM-DD]      all journals for one day (default: today)
/jweek                  last 7 days: triggers, fixes, low episodes
/task <capability>      launch opencode to build a pending one (asks first)
/again [1-5|list]       repeat your last command (bare = newest);
                        1-5 = pick from the last 5 different commands,
                        list = show the numbered options (alias: /r)

Wrong command: /shutdwon   I answer with the closest working command
                        (e.g. "Did you mean: /shutdownpc"), never silence

Plain text - routed automatically:
  D:\Projects                    -> list that folder
  what i have on desktop         -> lists your Desktop
  show my downloads              -> lists your Downloads
  check c drive space            -> answer read from this system
  how much ram do I have         -> answer read from this system
  how to select next             -> answers with the matching commands
  anything else                  -> web search

Force a web search:
  ?how to speed up an old laptop
  search: best budget gpu
  /web how to speed up an old laptop

Reply to a text message with /write <path> to save that text.
Reply to a file with /write <path> to save a copy in the workspace.

Only your Telegram ID is accepted. Paths are confined to
WORKSPACE_ROOTS. Anything that changes the system (/delete, /run,
overwriting a file) always asks for approval first.
"""


_DAY_WORD_RE = re.compile(
    r'\b(yesterday|today|last night|day before|this week|last week)\b'
    r'|\blast\s+(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)\s+days?\b'
    r'|\b\d{4}-\d{2}-\d{2}\b'
)
_DAY_ALERT_RE = re.compile(r'\b(alerts?|signals?|setups?|trades?)\b')
_DAY_OUTCOME_RE = re.compile(
    r'\b(work|works|worked|win|wins|won|favour|favor|result|results|perform|hit|hits)\b'
)


def _day_report_intent(text: str) -> str | None:
    """'how many of yesterday's alerts worked' -> 'yesterday' (or the date)."""
    lower = re.sub(r'\s+', ' ', text.lower()).strip()
    if _TASK_GUARD_RE.search(lower):
        return None
    match = _DAY_WORD_RE.search(lower)
    if match is None:
        return None
    if not _DAY_ALERT_RE.search(lower) or not _DAY_OUTCOME_RE.search(lower):
        return None
    return match.group(0)


_ALERT_NOUN_RE = re.compile(r'\b(alerts?|signals?|setups?|families|family|strateg(?:y|ies))\b')
_ALERT_WORK_RE = re.compile(
    r'\b(which|best|worst|work|works|worked|working|rank|ranked|reliable|win\s*rate)\b'
)
_OPPORTUNITY_RE = re.compile(
    r'\b(opportunit(?:y|ies)|what can i trade|trade now|setup right now)\b'
)
_TASK_GUARD_RE = re.compile(r'\b(start|begin|keep)\s+working\s+on\b|\bimplement\b|\bbuild\b')


def _alert_intent(text: str) -> str | None:
    """'which alerts work' -> stats, 'any opportunity now' -> opportunity."""
    lower = re.sub(r'\s+', ' ', text.lower()).strip()
    if _TASK_GUARD_RE.search(lower):
        return None
    if _ALERT_NOUN_RE.search(lower) and _ALERT_WORK_RE.search(lower):
        return 'stats'
    if _OPPORTUNITY_RE.search(lower):
        return 'opportunity'
    return None


def _signal_intent(text: str) -> str | None:
    """Understand common plain-English requests about TradingBuddy alerts."""
    lower = re.sub(r'\s+', ' ', text.lower()).strip()
    has_signal_word = bool(re.search(r'\b(signals?|alerts?|setup|trade)\b', lower))
    has_natgas_alert = 'natgasmini' in lower and bool(
        re.search(r'\b(buy|sell|long|short)\b', lower)
    )
    if has_natgas_alert:
        return 'analyze'
    if (
        has_signal_word
        and re.search(
            r'\b(compare|comparison|check|vs\.?|versus|against|follow|match|reconcile)\b', lower
        )
        and re.search(r'\b(chart|graph|plot)\b', lower)
    ):
        return 'chart'
    if re.search(
        r'\b(open|running|active|current|closed|position|positions|p\s*&\s*l|pnl)\b', lower
    ) and (has_signal_word or 'position' in lower or 'pnl' in lower):
        return 'positions'
    if has_signal_word and re.search(
        r'\b(today|daily|eod|end of day|history|performance|result|review|worked)\b',
        lower,
    ):
        return 'review'
    if re.search(
        r'\b(should i|can i|which|what|latest|current|follow|take|go|no go|decision|valid)\b',
        lower,
    ) and (has_signal_word or 'natgas' in lower):
        return 'latest'
    return None


def _cfg(context: ContextTypes.DEFAULT_TYPE) -> Config:
    return context.bot_data['config']


def _store(context: ContextTypes.DEFAULT_TYPE) -> PendingStore:
    return context.bot_data['pending']


def _cwd(context: ContextTypes.DEFAULT_TYPE, config: Config) -> Path:
    return context.chat_data.get('cwd') or config.workspace_roots[0]


def _raw_args(message: Message) -> str:
    text = message.text or ''
    parts = text.split(maxsplit=1)
    return parts[1].strip() if len(parts) > 1 else ''


def _split_path_and_content(raw: str) -> tuple[str, str]:
    raw = raw.lstrip()
    if raw[:1] in {'"', "'"}:
        quote = raw[0]
        end = raw.find(quote, 1)
        if end == -1:
            return raw, ''
        return raw[1:end], raw[end + 1 :].strip()
    parts = raw.split(maxsplit=1)
    if not parts:
        return '', ''
    return parts[0], parts[1] if len(parts) > 1 else ''


def _looks_like_path(text: str) -> bool:
    if '\n' in text or len(text) > 300:
        return False
    return (
        bool(re.match(r'^[A-Za-z]:[\\/]', text))
        or text.startswith(('\\', '~', './', '../', '.\\', '..\\'))
        or '\\' in text
    )


DISK_WORDS = (
    r'\bdisk\b',
    r'\bdrive\b',
    r'\bstorage\b',
    r'\bpartition\b',
    r'\bfree space\b',
    r'\bavailable space\b',
    r'\bspace left\b',
    r'\bspace on\b',
)
INFO_WORDS = (
    r'\bmemory\b',
    r'\bram\b',
    r'\bcpu\b',
    r'\bprocessor\b',
    r'\bhardware\b',
    r'\bmy computer\b',
    r'\bmy pc\b',
    r'\bsystem info\b',
    r'\bmachine info\b',
)
HARD_SEARCH = (
    r'\bhow to\b',
    r'\bhow do i\b',
    r'\bhow do you\b',
    r'\bexplain\b',
    r'\bdifference between\b',
    r'\bbest\b',
    r'\btop\b',
    r'\blist of\b',
    r'\bwrite a\b',
    r'\bmake a\b',
    r'\btutorial\b',
    r'\bexample\b',
)
SOFT_SEARCH = (
    r'\bwhat is\b',
    r'\bwhat are\b',
    r'\bwhy\b',
    r'\bwho is\b',
    r'\bwho are\b',
)
PERSONAL = (
    r'\bmy\b',
    r'\bour\b',
    r'\bhow much\b',
    r'\bhow many\b',
    r'\bdo i have\b',
    r'\bis left\b',
    r'\bavailable\b',
    r'\bfree\b',
    r'\bthis pc\b',
    r'\bthis computer\b',
)


def _mentions(lower: str, patterns: tuple[str, ...]) -> bool:
    """Word-boundary matching, so 'top' does not fire inside 'desktop'."""
    return any(re.search(pattern, lower) for pattern in patterns)


def _extract_disk_target(text: str) -> str | None:
    match = re.search(r"\b([a-z]):(?:[\\/][^\s'\";,]*)?", text)
    if match:
        return match.group(0)
    match = re.search(r'\b([a-z])\s+drive\b', text)
    if match:
        return match.group(1) + ':'
    return None


def _system_intent(text: str) -> tuple[str, str | None] | None:
    """Map plain text onto a system action, or None to fall back to search."""
    lower = text.lower()
    target = _extract_disk_target(lower)
    wants_disk = (
        _mentions(lower, DISK_WORDS)
        or target is not None
        or (re.search(r'\bspace\b', lower) is not None and _mentions(lower, PERSONAL))
    )
    wants_info = _mentions(lower, INFO_WORDS)
    if not (wants_disk or wants_info):
        return None
    if _mentions(lower, HARD_SEARCH):
        return None
    if _mentions(lower, SOFT_SEARCH) and not _mentions(lower, PERSONAL):
        return None
    if wants_disk:
        return ('disk', target)
    return ('sysinfo', None)


FOLDER_ALIASES = {
    'downloads': 'Downloads',
    'download': 'Downloads',
    'documents': 'Documents',
    'document': 'Documents',
    'pictures': 'Pictures',
    'photos': 'Pictures',
    'music': 'Music',
    'videos': 'Videos',
    'video': 'Videos',
    'appdata': 'AppData',
    'desktop': 'Desktop',
    'home': '',
}

LIST_PATTERNS = (
    r"\bwhat(?:'s| is| are)\s+(?:on|in|inside)\b",
    r'\bwhat\s+(?:do\s+)?i\s+(?:have|see|got)\b',
    r"\bwhat\s+i(?:'ve| have)\s+got\b",
    r'\b(?:show|list|open|display|print|count|give)\b',
    r'\b(?:files?|folders?|items?|things|stuff)\b.*\b(?:on|in|inside|of)\b',
    r'\bhow\s+many\s+(?:files?|folders?|items?)\b',
    r'\bcontents?\s+of\b',
    r'\bnames?\s+of\b',
    r'\bsee\s+what\b',
)

BARE_WORDS = {
    'my',
    'the',
    'this',
    'that',
    'on',
    'in',
    'at',
    'to',
    'of',
    'a',
    'an',
    'please',
    'now',
    'file',
    'files',
    'folder',
    'folders',
    'dir',
    'directory',
}


def _alias_path(word: str) -> str:
    sub = FOLDER_ALIASES[word]
    home = Path.home()
    candidates = [home / sub, home / 'OneDrive' / sub]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return str(candidates[0])


def _list_intent(text: str) -> str | None:
    """Return the folder to list when the text asks what is inside it."""
    lower = text.lower()
    if _mentions(lower, HARD_SEARCH):
        return None
    alias = next(
        (word for word in FOLDER_ALIASES if re.search(rf'\b{re.escape(word)}\b', lower)),
        None,
    )
    if alias is None:
        return None
    if any(re.search(pattern, lower) for pattern in LIST_PATTERNS):
        return _alias_path(alias)
    words = re.findall(r"[a-z']+", lower)
    if words and all(word.strip("'") in BARE_WORDS or word in FOLDER_ALIASES for word in words):
        return _alias_path(alias)
    return None


def _forced_query(text: str) -> str | None:
    """' ?query' or 'search: query' means: skip the routing, just search."""
    stripped = text.strip()
    if stripped.startswith('?'):
        query = stripped[1:].strip()
        return query or None
    match = re.match(r'^(?:search|web|google|look\s*up)\s*[:\-]\s*(.+)$', stripped, re.IGNORECASE)
    if match:
        return match.group(1).strip() or None
    return None


# Plain phrases that should show the full help text.
_HELP_PHRASES = {
    'help',
    'show help',
    'help please',
    'commands',
    'list commands',
    'what can you do',
    'what can you do?',
    'menu',
    'help menu',
}

# Questions that ask HOW to do something with the assistant.
_HOW_PATTERN = re.compile(
    r'\b(?:how (?:to|do i|do we|can i|can we|does|would i|should i)'
    r"|what(?:'s| is) the (?:command|way|button|option|shortcut)"
    r'|which command|tell me how'
    r'|how does (?:the )?(?:assistant|bot))\b',
    re.IGNORECASE,
)

# Keyword topic -> curated command answer. First match wins.
_HELP_TOPICS: list[tuple[str, str]] = [
    (
        r'\b(?:select|selection|next|previous|prev|switch|switching|navigate|navigation|tab|tabs)\b',
        'Selecting and switching:\n'
        '  /tab <n>          switch to browser tab n (/tabs lists them)\n'
        '  /docnext /docprev next/previous page of the open document\n'
        '  /win focus <app>  bring a window to the front (e.g. /win focus comet)\n'
        '  /remote           buttons: \u2b05\ufe0f\u2b06\ufe0f\u2b07\ufe0f\u27a1\ufe0f move the mouse cursor\n'
        '(send /help for everything)',
    ),
    (
        r'\b(?:click|clicking|mouse|cursor|pointer|tap|tapping|double.?click|right.?click|drag)\b',
        'Mouse control:\n'
        '  /click [window ::] [x y] [left|right|middle] [double]\n'
        '  /rclick /dblclick /drag <x1> <y1> <x2> <y2>\n'
        '  /move <x> <y>   /nav <up|down|left|right> [px]   /pos\n'
        '  /remote         button panel with a live screen view\n'
        '(send /help for everything)',
    ),
    (
        r'\b(?:scroll|wheel|scrolling)\b',
        'Scrolling:\n'
        '  /scroll [up|down|\u00b1n] [x y]     e.g. /scroll down 10\n'
        '  /remote has \u25b2 / \u25bc scroll buttons\n'
        '(send /help for everything)',
    ),
    (
        r'\b(?:screenshot|screen shot|screen capture|capture the screen|see the screen|take a shot)\b',
        'Screenshots:\n'
        '  /shot [window]   full screen, one window, or "active"\n'
        '  /remote          live view that refreshes after every tap\n'
        '(send /help for everything)',
    ),
    (
        r'\b(?:browser|url|link|chrome|edge|comet|brave|opera|internet|website|web page)\b',
        'Browser control:\n'
        '  /tabs            list open tabs\n'
        '  /tab <n>         switch to tab n\n'
        '  /bopen <url>     open a url in a new tab\n'
        '  /bstart [name]   first time only: restart with debugging\n'
        '(send /help for everything)',
    ),
    (
        r'\b(?:open|close|start|launch|quit|maximize|maximise|minimize|minimise|restore|focus|window|windows|app|application|snap|tile|arrange|explorer|reveal)\b',
        'Apps and windows:\n'
        '  /open <app>              start or focus an app\n'
        '  /close <app>             close it (asks first)\n'
        '  /win max|min|restore|focus|left|right|top|bottom|center <app>\n'
        '  /appmenu <app>           buttons for safe window actions\n'
        '  /reveal [path]           open a folder in Explorer\n'
        '  /apps                    list visible windows with PID\n'
        '(send /help for everything)',
    ),
    (
        r'\b(?:file|folder|directory|list|read|write|append|delete|save|rename|documents?|finddoc)\b',
        'Files and folders:\n'
        '  /ls /read /write /append /delete /info\n'
        '  /finddoc <name> /docopen <name> /doc <name>\n'
        '(send /help for everything)',
    ),
    (
        r'\b(?:type|typing|keyboard|keys|key|hotkey|shortcut|paste|pasting|enter text|input|typing mode)\b',
        'Keyboard and typing:\n'
        '  /keys <keys>      e.g. /keys enter, /keys ctrl+s, /keys alt+tab\n'
        '  /sendtext <text>  long text into the active window\n'
        '  /clear            select all and delete\n'
        '  /typeon /typeoff  type plain chat messages into the active window\n'
        '(send /help for everything)',
    ),
    (
        r'\b(?:search|google|look up|web search|find online)\b',
        'Web search:\n'
        '  /search <query>   (aliases /s, /web)\n'
        '  or just prefix with ?:  ?how to speed up a laptop\n'
        '(send /help for everything)',
    ),
    (
        r'\b(?:shut down|shutdown|shutdownpc|restartpc|restart the (?:pc|computer)|reboot|power off)\b',
        'Power:\n'
        '  /restartpc   restart the computer (asks first)\n'
        '  /shutdownpc  shut it down (asks first)\n'
        '  /restart     restart only the assistant process\n'
        '(send /help for everything)',
    ),
]


def _help_intent(text: str) -> str | None:
    """Answer 'how do I...' questions with the matching assistant commands.

    Returns None when the text is not a help question, so the rest of the
    router (paths, apps, web search) keeps handling it as before.
    """
    stripped = text.strip().lower().rstrip('!?.')
    if stripped in _HELP_PHRASES:
        return HELP_TEXT
    if not _HOW_PATTERN.search(text):
        return None
    for pattern, answer in _HELP_TOPICS:
        if re.search(pattern, text, re.IGNORECASE):
            return answer
    return None


# --- small talk + follow-ups (no API key; pure patterns) ---

_GREET_REPLIES = [
    'Hey! What do you need?',
    'Hi. Ready when you are.',
    'Hello — what are we doing?',
    "Hey there. What's up?",
]
_HOWAREYOU_REPLIES = [
    "Running fine — this PC is up and I'm ready. What do you need?",
    'All good on my end. What can I do for you?',
    "Doing well, thanks for asking. What's next?",
]
_THANKS_REPLIES = [
    "You're welcome.",
    'Anytime.',
    'Happy to help.',
    "No problem — that's what I'm here for.",
]
_BYE_REPLIES = [
    'See you.',
    'Later — ping me when you need something.',
    'Bye!',
    'Take care.',
]
_WHOAREYOU_REPLIES = [
    "I'm your Telegram assistant on this PC — I can open apps, move the mouse, "
    'search the web, read folders, and more. Send /help for the full list.',
    "I'm the bot running on this machine. Type /help to see what I can do.",
]
_JOKE_REPLIES = [
    "I'd tell you a UDP joke, but you might not get it.",
    "There are 10 kinds of people: those who understand binary and those who don't.",
    'Why do programmers prefer dark mode? Because light attracts bugs.',
    "I would make a chemistry joke, but I'd get no reaction.",
    "A SQL query walks into a bar, approaches two tables and asks: 'May I join you?'",
]

_GREET_PATTERN = re.compile(
    r'^(?:hi|hello|hey|yo|howdy|hiya|sup|good\s+(?:morning|afternoon|evening)'
    r'|morning|evening)\b(?:\s+(?:there|friend|bot|assistant|man|bro))?\s*[.!]?$',
    re.IGNORECASE,
)
_HOWAREYOU_PATTERN = re.compile(
    r"^(?:how(?:'s| is| are)?\s+(?:it\s+going|you(?:\s+doing)?|things)|"
    r"what(?:'s| is)\s+up|how\s+do\s+you\s+feel)\b\s*[.?]?$",
    re.IGNORECASE,
)
_THANKS_PATTERN = re.compile(
    r'^(?:thanks|thank\s+you|thx|ty|cheers|appreciate\s+it|tysm)\b'
    r'(?:\s+(?:so\s+much|a\s+lot|for\s+.*))?\s*[.!]?$',
    re.IGNORECASE,
)
_BYE_PATTERN = re.compile(
    r'^(?:bye|goodbye|see\s+you|later|cya|good\s*night|take\s+care|gtg)\b'
    r'(?:\s+(?:soon|later|now|ya|you))?\s*[.!]?$',
    re.IGNORECASE,
)
_WHOAREYOU_PATTERN = re.compile(
    r"^(?:who\s+are\s+you|what\s+are\s+you|your\s+name|what(?:'s| is)\s+your\s+name"
    r'|introduce\s+yourself)\s*[.?]?$',
    re.IGNORECASE,
)
_JOKE_PATTERN = re.compile(
    r'^(?:tell\s+(?:me\s+)?a\s+joke|make\s+me\s+laugh|say\s+something\s+funny'
    r'|joke\s+please|another\s+joke)\s*[.!]?$',
    re.IGNORECASE,
)
_REPEAT_PATTERN = re.compile(
    r'^(?:please\s+)?(?:(?:do|run|try|repeat|redo)(?:\s+it)?\s+again'
    r'|again|once\s+more|repeat(?:\s+that)?|same\s+(?:thing|one|again)'
    r'|do\s+that\s+again|try\s+(?:that|it)\s+again'
    r'|(?:open|show|run|do|try)\s+(?:it|that|this|me|the\s+same))\s*[.!]?$',
    re.IGNORECASE,
)
_WHATLAST_PATTERN = re.compile(
    r'^(?:what\s+(?:did\s+you\s+do|was\s+that|did\s+you\s+just\s+do)'
    r"|what(?:'s| was)\s+the\s+last\s+(?:thing|action|command)"
    r'|what\s+did\s+you\s+just\s+do)\s*[.?]?$',
    re.IGNORECASE,
)


def _chat_intent(text: str) -> str | None:
    """Small talk / follow-up phrases -> kind, or None to keep routing.

    Kinds: greet, howareyou, thanks, bye, whoareyou, joke, again, whatlast.
    """
    stripped = text.strip()
    if not stripped or len(stripped) > 80:
        return None
    if _GREET_PATTERN.match(stripped):
        return 'greet'
    if _HOWAREYOU_PATTERN.match(stripped):
        return 'howareyou'
    if _THANKS_PATTERN.match(stripped):
        return 'thanks'
    if _BYE_PATTERN.match(stripped):
        return 'bye'
    if _WHOAREYOU_PATTERN.match(stripped):
        return 'whoareyou'
    if _JOKE_PATTERN.match(stripped):
        return 'joke'
    if _WHATLAST_PATTERN.match(stripped):
        return 'whatlast'
    if _REPEAT_PATTERN.match(stripped):
        return 'again'
    return None


def _chat_reply(kind: str) -> str:
    table = {
        'greet': _GREET_REPLIES,
        'howareyou': _HOWAREYOU_REPLIES,
        'thanks': _THANKS_REPLIES,
        'bye': _BYE_REPLIES,
        'whoareyou': _WHOAREYOU_REPLIES,
        'joke': _JOKE_REPLIES,
    }
    return random.choice(table.get(kind, ['Okay.']))


# ---------------------------------------------------------------------------
# Explorer reveal — "open this folder in explorer" / /reveal [path]
# ---------------------------------------------------------------------------

_REVEAL_WITH_EXPLORER = re.compile(
    r'\bin\s+(?:windows\s+)?(?:file\s+)?explorer\b|\breveal\b|\bexplore\b',
    re.IGNORECASE,
)


def _reveal_intent(text: str) -> str | None:
    """Return a path to open in Explorer ('' = use cwd/last list), or None."""
    stripped = text.strip()
    if not stripped or len(stripped) > 400:
        return None
    if not _REVEAL_WITH_EXPLORER.search(stripped):
        return None
    lower = stripped.lower()
    if re.search(r'\bhow to\b|\btutorial\b|\bbest\b', lower):
        return None
    abs_path = re.search(r"([A-Za-z]:[\\/][^\s'\"]+)", stripped)
    if abs_path:
        return abs_path.group(1)
    rest = re.sub(
        r'^(?:open|show|reveal|display|explore)\s+',
        '',
        stripped,
        flags=re.IGNORECASE,
    )
    rest = re.sub(
        r'\s+in\s+(?:windows\s+)?(?:file\s+)?explorer\s*$',
        '',
        rest,
        flags=re.IGNORECASE,
    )
    rest = re.sub(
        r'^in\s+(?:windows\s+)?(?:file\s+)?explorer\s*$',
        '',
        rest,
        flags=re.IGNORECASE,
    )
    rest = re.sub(
        r'^(?:this|that|the|my|a|an)\s+',
        '',
        rest,
        flags=re.IGNORECASE,
    )
    rest = re.sub(
        r'\s+(?:folder|directory|file|path|it|here)$',
        '',
        rest,
        flags=re.IGNORECASE,
    )
    rest = re.sub(
        r'^(?:folder|directory|file|path|it|here)$',
        '',
        rest,
        flags=re.IGNORECASE,
    )
    rest = rest.strip().rstrip('!.?')
    if not rest:
        return ''
    if re.fullmatch(r'(?:in|the|a|an|my|this|that|current|some)?', rest, re.IGNORECASE):
        return ''
    if re.fullmatch(r'[A-Za-z0-9_\-.\\/ ]+', rest) and len(rest) < 180:
        return rest
    return ''


def _reveal_target(context: ContextTypes.DEFAULT_TYPE, config: Config, raw: str) -> Path:
    if raw:
        return resolve_path(
            raw,
            base=_cwd(context, config),
            roots=config.workspace_roots,
            must_exist=True,
        )
    last = context.chat_data.get('last_action')
    if last and last.get('kind') == 'list':
        return Path(last['payload'])
    return _cwd(context, config)


async def _reveal_flow(update: Update, context: ContextTypes.DEFAULT_TYPE, raw: str) -> None:
    config = _cfg(context)
    try:
        path = await asyncio.to_thread(_reveal_target, context, config, raw)
    except (SecurityError, actions.ActionError) as exc:
        await _handle_action_error(update, exc)
        return
    await _run_and_send_action(update, apps.reveal_path, path)


async def cmd_reveal(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    raw = _raw_args(update.effective_message)
    await _reveal_flow(update, context, raw)


# ---------------------------------------------------------------------------
# App options menu — "options for notepad" / /appmenu <app> -> inline buttons
# ---------------------------------------------------------------------------

_APP_MENU_PATTERNS = (
    r'^(?:options?|actions?|menu)\s+(?:for\s+|with\s+|of\s+|on\s+)?(.+?)\s*[.?]?$',
    r'^what\s+can\s+i\s+do\s+with\s+(.+?)\s*[.?]?$',
    r'^what\s+to\s+do\s+with\s+(.+?)\s*[.?]?$',
    r'^show\s+(?:me\s+)?(?:the\s+)?(?:options?|actions?|menu)\s+(?:for\s+|with\s+)?(.+?)\s*[.?]?$',
    r'^app\s+(?:menu|options|actions)\s+(.+?)\s*[.?]?$',
)


def _app_menu_intent(text: str) -> str | None:
    stripped = text.strip()
    lower = stripped.lower()
    if lower in _HELP_PHRASES or _HOW_PATTERN.search(stripped):
        return None
    for pattern in _APP_MENU_PATTERNS:
        match = re.match(pattern, stripped, re.IGNORECASE)
        if match:
            name = match.group(1).strip()
            if name and len(name) < 80:
                return name
    return None


def _app_menu_keyboard(app: str) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton('Focus', callback_data=f'a:focus:{app}'),
            InlineKeyboardButton('Maximize', callback_data=f'a:maximize:{app}'),
        ],
        [
            InlineKeyboardButton('Minimize', callback_data=f'a:minimize:{app}'),
            InlineKeyboardButton('Restore', callback_data=f'a:restore:{app}'),
        ],
        [
            InlineKeyboardButton('Snap Left', callback_data=f'a:left:{app}'),
            InlineKeyboardButton('Snap Right', callback_data=f'a:right:{app}'),
        ],
        [
            InlineKeyboardButton('Snap Top', callback_data=f'a:top:{app}'),
            InlineKeyboardButton('Snap Bottom', callback_data=f'a:bottom:{app}'),
        ],
        [
            InlineKeyboardButton('Center', callback_data=f'a:center:{app}'),
            InlineKeyboardButton('Screenshot', callback_data=f'a:shot:{app}'),
        ],
        [InlineKeyboardButton('Close…', callback_data=f'a:close:{app}')],
    ]
    return InlineKeyboardMarkup(rows)


async def _send_app_menu(update: Update, app: str) -> None:
    message = update.effective_message
    await message.reply_text(
        f'Options for {app} — pick an action:',
        reply_markup=_app_menu_keyboard(app),
    )


async def cmd_appmenu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    name = _raw_args(update.effective_message)
    if not name:
        await update.effective_message.reply_text(
            'Usage: /appmenu <app>\nExample: /appmenu notepad'
        )
        return
    await _send_app_menu(update, name)


async def on_app_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None or not query.data:
        return
    if not await authorize(update, context):
        await query.answer('Unauthorized.')
        return
    await query.answer()
    data = query.data[2:]  # strip "a:"
    action, _, app = data.partition(':')
    if not app:
        return
    if action == 'close':
        await _close_flow(update, context, app)
        return
    if action == 'shot':
        await _send_screenshot(update, app)
        return
    if action in apps.ARRANGE_ACTIONS:
        await _run_and_send_action(update, apps.arrange_window, action, app)
        return
    alias = {'max': 'maximize', 'min': 'minimize'}.get(action, action)
    await _run_and_send_action(update, apps.control_window, alias, app)


# ---------------------------------------------------------------------------
# Multi-step tasks — "maximize notepad then type hello" / "a; b"
# ---------------------------------------------------------------------------

_STEP_SPLIT = re.compile(r'\s+then\s+|;\s*|\s+and\s+then\s+|\s+after that\s+', re.IGNORECASE)
_STEP_TYPE = re.compile(r'^(?:type|write|enter)\s+(.+)$', re.IGNORECASE)
_STEP_KEYS = re.compile(r'^(?:press|send|hit|keys?)\s+(.+)$', re.IGNORECASE)
_STEP_SHOT = re.compile(r'^(?:take\s+)?(?:a\s+)?screenshot(?:\s+(?:of\s+)?(.+))?$', re.IGNORECASE)
_RISKY_STEP_KINDS = frozenset({'type', 'keys', 'close'})


def _split_steps(text: str) -> list[str]:
    return [part.strip() for part in _STEP_SPLIT.split(text) if part.strip()]


def _parse_step(step: str) -> dict | None:
    s = step.strip()
    if not s:
        return None
    match = _STEP_TYPE.match(s)
    if match:
        return {'kind': 'type', 'text': match.group(1)}
    match = _STEP_KEYS.match(s)
    if match:
        return {'kind': 'keys', 'keys': match.group(1)}
    match = _STEP_SHOT.match(s)
    if match:
        return {'kind': 'shot', 'query': (match.group(1) or '').strip()}
    nav = _page_nav_intent(s)
    if nav and nav[0] in ('top', 'bottom', 'find', 'move'):
        return {'kind': 'page', 'action': nav[0], 'query': nav[1]}
    app = _app_intent(s)
    if app:
        action, name = app
        if action == 'close':
            return {'kind': 'close', 'app': name}
        if (
            action == 'open'
            or action in apps.ARRANGE_ACTIONS
            or action
            in (
                'maximize',
                'minimize',
                'restore',
                'focus',
            )
        ):
            return {'kind': 'app', 'action': action, 'app': name}
    return None


async def _exec_step(update: Update, context: ContextTypes.DEFAULT_TYPE, step: dict) -> str:
    kind = step['kind']
    if kind == 'app':
        action, name = step['action'], step['app']
        if action == 'open':
            result = await asyncio.to_thread(apps.open_application, name)
        elif action in apps.ARRANGE_ACTIONS:
            result = await asyncio.to_thread(apps.arrange_window, action, name)
        else:
            result = await asyncio.to_thread(apps.control_window, action, name)
        return (result.text or action).splitlines()[0]
    if kind == 'close':
        result = await asyncio.to_thread(apps.close_window, step['app'])
        return (result.text or 'closed').splitlines()[0]
    if kind == 'type':
        await asyncio.to_thread(actions.send_text, step['text'])
        return 'typed'
    if kind == 'keys':
        await asyncio.to_thread(actions.send_keys, step['keys'])
        return 'keys sent'
    if kind == 'shot':
        await _send_screenshot(update, step['query'])
        return 'screenshot sent'
    if kind == 'page':
        await _run_page_nav(update, context, (step['action'], step['query']))
        return f'page {step["action"]}'
    raise actions.ActionError(f'Unknown step kind: {kind}')


async def _run_multistep(
    update: Update, context: ContextTypes.DEFAULT_TYPE, raw_steps: list[str]
) -> None:
    parsed: list[tuple[str, dict]] = []
    for raw in raw_steps:
        step = _parse_step(raw)
        if step is None:
            await send_text(
                update.effective_message,
                f"I don't understand step: {raw!r}\n"
                'Supported: open/max/min/focus/snap <app>, type <text>, '
                'press <keys>, screenshot, go to top/bottom, find <text>',
            )
            return
        parsed.append((raw, step))

    plan = '\n'.join(f'{i + 1}. {raw}' for i, (raw, _) in enumerate(parsed))
    needs_confirm = any(s['kind'] in _RISKY_STEP_KINDS for _, s in parsed)

    async def _run_chain() -> ActionResult:
        notes: list[str] = []
        for raw, step in parsed:
            try:
                note = await _exec_step(update, context, step)
                notes.append(f'OK  {raw}' + (f' - {note}' if note else ''))
            except (actions.ActionError, SecurityError) as exc:
                notes.append(f'FAIL {raw} - {exc}')
                break
            await asyncio.sleep(0.35)
        return ActionResult(f'Multi-step ({len(parsed)}):\n' + '\n'.join(notes))

    if needs_confirm:
        await ask_confirmation(update, context, f'Multi-step plan:\n{plan}', _run_chain)
        return
    try:
        result = await _run_chain()
    except (SecurityError, actions.ActionError) as exc:
        await _handle_action_error(update, exc)
        return
    await send_result(update.effective_message, result)


def _remember(context: ContextTypes.DEFAULT_TYPE, kind: str, payload, label: str) -> None:
    context.chat_data['last_action'] = {
        'kind': kind,
        'payload': payload,
        'label': label,
    }


async def _repeat_last(update: Update, context: ContextTypes.DEFAULT_TYPE, kind: str) -> None:
    """Re-run (or describe) the last plain-text action in this chat."""
    message = update.effective_message
    last = context.chat_data.get('last_action')
    if not last:
        if kind == 'whatlast':
            await send_text(message, "I haven't done anything in this chat yet.")
        else:
            await send_text(
                message,
                'Nothing to repeat yet — do something first (e.g. list a folder '
                'or find text), then say "again".',
            )
        return
    if kind == 'whatlast':
        await send_text(message, f'Last thing I did: {last.get("label", "unknown")}')
        return
    action_kind = last.get('kind')
    payload = last.get('payload')
    label = last.get('label', 'last action')
    if action_kind == 'page_nav':
        await _run_page_nav(update, context, tuple(payload))
        return
    if action_kind == 'list':
        try:
            path = resolve_path(
                payload, base=_cwd(context, _cfg(context)), roots=_cfg(context).workspace_roots
            )
            result = await asyncio.to_thread(actions.list_directory, path)
        except (SecurityError, actions.ActionError) as exc:
            await _handle_action_error(update, exc)
            return
        await send_result(message, result)
        return
    if action_kind == 'app':
        action, app = payload
        if action == 'close':
            await _close_flow(update, context, app)
        elif action == 'open':
            await _run_and_send_action(update, apps.open_application, app)
        elif action in apps.ARRANGE_ACTIONS:
            await _run_and_send_action(update, apps.arrange_window, action, app)
        else:
            await _run_and_send_action(update, apps.control_window, action, app)
        return
    if action_kind == 'multistep':
        await _run_multistep(update, context, payload)
        return
    if action_kind == 'reveal':
        await _reveal_flow(update, context, payload or '')
        return
    if action_kind == 'shot':
        await _send_screenshot(update, payload or '')
        return
    if action_kind == 'system':
        await _run_intent(update, context, payload[0], payload[1])
        return
    if action_kind == 'search':
        config = _cfg(context)
        try:
            result = await asyncio.to_thread(actions.web_search, payload, config.search_results)
        except actions.ActionError as exc:
            await _handle_action_error(update, exc)
            return
        await send_result(message, result)
        return
    await send_text(message, f'Cannot repeat: {label}')


_PAGE_FIND_PATTERN = re.compile(
    r'\b(?:go\s+to|goto|jump\s+to|find|search\s+for)\s+(.+?)'
    r'(?:\s+on\s+(?:the\s+)?(?:page|webpage|site|window|screen|document|app))?'
    r'\s*$',
    re.IGNORECASE,
)
_PAGE_TOP_PATTERN = re.compile(
    r'\b(?:go\s+to|goto|jump(?:\s+to)?|scroll|take\s+me|bring\s+me)\s+'
    r'(?:me\s+)?(?:to\s+)?'
    r'(?:the\s+)?(?:top|upper\s+(?:scroll|part|end)|beginning|start)'
    r'(?:\s+of\s+(?:the\s+)?(?:page|screen|document|site|chart|window))?\b',
    re.IGNORECASE,
)
_PAGE_BOTTOM_PATTERN = re.compile(
    r'\b(?:go\s+to|goto|jump(?:\s+to)?|scroll|take\s+me|bring\s+me)\s+'
    r'(?:me\s+)?(?:to\s+)?'
    r'(?:the\s+)?(?:bottom|lower\s+(?:scroll|part|end)'
    r'|end\s+of\s+(?:the\s+)?(?:page|document|site|chart|window))'
    r'(?:\s+of\s+(?:the\s+)?(?:page|screen|document|site|chart|window))?\b',
    re.IGNORECASE,
)
# File/folder/app requests are not in-window text searches.
_FIND_BLOCKLIST = re.compile(
    r'\b(?:files?|folders?|documents?|downloads?|desktop|pictures?|photos?|'
    r'music|videos?|settings|store|shop|applications?|programs?|'
    r'control\s+panel|this\s+pc|start\s+menu)\b',
    re.IGNORECASE,
)
# "go to 500 300", "goto 500,300", "move cursor to x 50 y 60", bare "500,300"
_PAGE_MOVE_PATTERN = re.compile(
    r'\b(?:go\s+to|goto|jump\s+to|move\s+(?:the\s+)?(?:(?:mouse|cursor)\s+)?to'
    r'|(?:mouse|cursor)\s+to)\s+'
    r'(?:x\s*[=:]\s*|x\s+)?(-?\d+(?:\.\d+)?)\s*'
    r'(?:,\s*|\s+)(?:y\s*[=:]\s*|y\s+)?(-?\d+(?:\.\d+)?)\s*$',
    re.IGNORECASE,
)
_PAGE_MOVE_BARE = re.compile(
    r'^(?:x\s*[=:]\s*|x\s+)?(-?\d+)\s*,\s*(?:y\s*[=:]\s*|y\s+)?(-?\d+)\s*$',
    re.IGNORECASE,
)


def _page_nav_intent(text: str) -> tuple[str, str | None] | None:
    """Word navigation: top / bottom / move-to-xy / find."""
    if _PAGE_TOP_PATTERN.search(text):
        return ('top', None)
    if _PAGE_BOTTOM_PATTERN.search(text):
        return ('bottom', None)
    move = _PAGE_MOVE_PATTERN.search(text) or _PAGE_MOVE_BARE.match(text)
    if move:
        return ('move', f'{move.group(1)},{move.group(2)}')
    match = _PAGE_FIND_PATTERN.search(text)
    if match:
        query = match.group(1).strip().strip('?!.,')
        if query and not _FIND_BLOCKLIST.search(query):
            return ('find', query)
    return None


APP_ACTION_WORDS = (
    ('maximize', ('maximize', 'maximise')),
    ('minimize', ('minimize', 'minimise')),
    ('restore', ('restore',)),
    ('focus', ('focus', 'foreground', 'bring', 'front', 'activate', 'show')),
    ('open', ('open', 'launch', 'start')),
    ('close', ('close', 'quit')),
    ('left', ('snap left', 'tile left', 'arrange left', 'move left', 'left half', 'snap to left')),
    (
        'right',
        ('snap right', 'tile right', 'arrange right', 'move right', 'right half', 'snap to right'),
    ),
    ('top', ('snap top', 'tile top', 'arrange top', 'top half', 'snap up')),
    ('bottom', ('snap bottom', 'tile bottom', 'arrange bottom', 'bottom half', 'snap down')),
    (
        'center',
        ('snap center', 'snap centre', 'center window', 'center the window', 'arrange center'),
    ),
)

NOISE_PROCESSES = {
    'cmd',
    'powershell',
    'pwsh',
    'conhost',
    'textinputhost',
    'runtimebroker',
    'searchhost',
    'startmenuexperiencehost',
    'shellexperiencehost',
    'applicationframehost',
    'sihost',
    'taskhostw',
    'systemsettings',
    'lockapp',
    'securityhealthsystray',
}

BLOCKED_APPS = {
    'python',
    'pythonw',
    'python3',
    'py',
    'powershell',
    'pwsh',
    'cmd',
    'bash',
    'sh',
    'zsh',
    'node',
    'npm',
    'npx',
    'git',
    'pip',
    'conhost',
    'wscript',
    'cscript',
    'rundll32',
    'mshta',
    'regsvr32',
}


def _running_process(lower: str) -> str | None:
    """Match text against the process names of visible windows."""
    tokens = apps.significant_tokens(lower)
    best: str | None = None
    for window in apps.list_windows():
        process = window.process.removesuffix('.exe')
        if not process or process in NOISE_PROCESSES:
            continue
        hit = False
        if (
            re.search(rf'(?<![a-z0-9]){re.escape(process)}(?![a-z0-9])', lower)
            or len(process) >= 4
            and process in tokens
            or any(len(token) >= 4 and token in process for token in tokens)
        ):
            hit = True
        if hit and (best is None or len(process) > len(best)):
            best = process
    return best


def _app_intent(text: str) -> tuple[str, str] | None:
    """Detect 'maximize comet', 'open notepad', ... -> (action, app)."""
    lower = text.lower()
    if _mentions(lower, HARD_SEARCH):
        return None

    for action, words in APP_ACTION_WORDS:
        match = None
        for word in words:
            match = re.search(rf'\b{re.escape(word)}\b', lower)
            if match:
                break
        if match is None:
            continue

        app = _running_process(lower)
        if app:
            return (action, app)

        if action in (
            'maximize',
            'minimize',
            'restore',
            'focus',
            'close',
            *apps.ARRANGE_ACTIONS,
        ) and re.search(r'\bbrowser\b', lower):
            running = {window.process.removesuffix('.exe') for window in apps.list_windows()}
            for name in browser.BROWSER_PROCESS_ORDER:
                if name in running:
                    return (action, name)

        if action == 'open':
            remaining = lower[match.end() :]
            for token in apps.significant_tokens(remaining):
                if token in BLOCKED_APPS:
                    return None
                if apps.find_executable(token):
                    return (action, token)
        return None
    return None


def split_message(text: str, limit: int = MAX_MESSAGE) -> list[str]:
    chunks: list[str] = []
    current = ''
    for line in text.splitlines():
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ''
            chunks.append(line[:limit])
            line = line[limit:]
        candidate = f'{current}\n{line}' if current else line
        if len(candidate) > limit:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks or ['']


async def send_text(message: Message, text: str) -> None:
    for chunk in split_message(text):
        await message.reply_text(chunk)


async def send_result(message: Message, result: ActionResult) -> None:
    if result.text:
        await send_text(message, result.text)
    if result.document:
        await message.reply_document(document=str(result.document), filename=result.document.name)


async def _safe_edit(query, text: str) -> None:
    try:
        await query.edit_message_text(text)
    except BadRequest as exc:
        if 'not modified' not in str(exc).lower():
            logger.debug('edit failed: %s', exc)


async def authorize(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    config = _cfg(context)
    user = update.effective_user
    user_id = user.id if user else 0
    if user and user.id in config.allowed_user_ids:
        return True
    if not config.allowed_user_ids:
        note = (
            'First-run mode.\n\n'
            f'Your Telegram ID is: {user_id}\n'
            'Put it in ALLOWED_USER_IDS inside .env and restart the bot.'
        )
    else:
        note = f'This bot is private. Your Telegram ID is: {user_id}'
    logger.warning('Unauthorized access from id=%s', user_id)
    message = update.effective_message
    if message:
        await message.reply_text(f'Unauthorized.\n\n{note}')
    return False


def _known_commands(context: ContextTypes.DEFAULT_TYPE) -> list[str]:
    return list(context.bot_data.get('known_commands') or [])


def unknown_command_reply(text: str, known: Iterable[str]) -> str:
    """Answer a mistyped /command with the closest working command(s).

    A typo used to match no handler at all, so the bot said nothing and
    looked dead.  Suggestions are ranked by similarity and only kept when
    they are close to the best match, so a wrong guess is never offered.
    """
    token = (text or '').strip().split()[:1]
    raw = token[0] if token else '/'
    name = raw.lstrip('/').split('@')[0].lower()
    pool = sorted({str(command).lstrip('/').lower() for command in known})
    matches: list[str] = []
    if name:
        ranked = sorted(
            ((difflib.SequenceMatcher(None, name, command).ratio(), command) for command in pool),
            reverse=True,
        )
        best = ranked[0][0] if ranked else 0.0
        matches = [command for ratio, command in ranked if ratio >= 0.5 and ratio >= best - 0.15][
            :3
        ]
        if not matches:
            matches = [command for command in pool if command.startswith(name[:2])][:3]
    if matches:
        hint = 'Did you mean: ' + ', '.join(f'/{match}' for match in matches)
    else:
        hint = 'No close match in my command list.'
    return f'Unknown command: {raw}\n\n{hint}\nSend /help for everything.'


async def on_unknown_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Catch every /command no handler claimed and suggest a working one."""
    chat = update.effective_chat
    if chat is not None and chat.type != 'private':
        return  # groups get no typo replies (commands there are not ours)
    if not await authorize(update, context):
        return
    message = update.effective_message
    if message is None:
        return
    known = _known_commands(context)
    if not known:
        return
    await send_text(message, unknown_command_reply(message.text or '', known))


# ---------------------------------------------------------------------------
# /again - repeat the last command, or pick from the last 5
# ---------------------------------------------------------------------------

AGAIN_COMMANDS = frozenset({'again', 'r'})


def _normalize_command(text: str | None) -> str | None:
    """Canonical '/cmd args' for history, or None when it must not be stored."""
    text = (text or '').strip()
    if not text.startswith('/'):
        return None
    parts = text.split(maxsplit=1)
    name = parts[0].lstrip('/').split('@')[0].lower()
    if not name or name in AGAIN_COMMANDS:
        return None
    return '/' + name + ((' ' + parts[1]) if len(parts) > 1 else '')


def _history_push(history: list, text: str) -> None:
    """Keep the last HISTORY_LIMIT distinct commands, newest first."""
    if text in history:
        history.remove(text)
    history.insert(0, text)
    del history[HISTORY_LIMIT:]


def _history_lines(history: list) -> str:
    if not history:
        return 'No command history yet.'
    lines = ['Last commands (1 = newest):']
    lines.extend(f'{i}. {text}' for i, text in enumerate(history, 1))
    return '\n'.join(lines)


def _find_command(application, name: str) -> CommandHandler | None:
    name = name.lower()
    for group in application.handlers.values():
        for handler in group:
            if isinstance(handler, CommandHandler) and name in handler.commands:
                return handler
    return None


def _is_allowed(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """authorize() without the reply - for the silent history recorder."""
    config = _cfg(context)
    user = update.effective_user
    if not user:
        return False
    return user.id in config.allowed_user_ids or not config.allowed_user_ids


# Commands that can take minutes (opencode, vision, a whole folder read).  One
# at a time per chat: /kill needs one target, and a second heavy run would only
# stack a second opencode process on top of the first.
LONG_COMMANDS = {
    'chartdecision',
    'signalchart',
    'alertvision',
    'opportunity',
    'learn',
    'task',
}
KILL_COMMANDS = ('kill', 'stop', 'abort')


def long_job(name: str, handler):
    """Wrap a long command so the chat knows what is running."""

    async def wrapped(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat = update.effective_chat
        chat_id = chat.id if chat else 0
        running = activity.active(chat_id)
        if running is not None:
            message = update.effective_message
            if message:
                await message.reply_text(
                    f'/{running.name} is still running '
                    f'({activity.elapsed_text(running)}).\n'
                    'Send /kill to stop it, then try again.'
                )
            return
        job = activity.start(name, chat_id)
        # Generate and set correlation ID for this long-running job
        from logging_utils import get_correlation_id, set_correlation_id
        corr_id = get_correlation_id()
        token = activity.CURRENT.set(job)
        corr_token = set_correlation_id(corr_id)
        try:
            return await handler(update, context)
        finally:
            activity.CURRENT.reset(token)
            activity.finish(job)
            set_correlation_id(None)  # reset after job completes

    wrapped.__name__ = getattr(handler, '__name__', f'cmd_{name}')
    return wrapped


async def cmd_kill(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/kill = stop the long command that is running (also /stop, /abort)."""
    if not await authorize(update, context):
        return
    message = update.effective_message
    chat = update.effective_chat
    chat_id = chat.id if chat else 0
    if activity.active(chat_id) is None:
        await send_text(message, 'Nothing is running right now.')
        return
    stopped = await asyncio.to_thread(activity.kill, chat_id)
    if stopped is None:
        await send_text(message, 'Nothing is running right now.')
        return
    note = (
        '' if stopped.pids else ' It had no child process to stop, so it ends at its own timeout.'
    )
    await send_text(
        message,
        f'Stopped /{stopped.name} after {activity.elapsed_text(stopped)}.{note}',
    )


async def on_record_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Group -1: remember every real command so /again can re-run it."""
    message = update.effective_message
    if message is None or not message.text:
        return
    if not _is_allowed(update, context):
        return
    canonical = _normalize_command(message.text)
    if canonical is None:
        return
    if _find_command(context.application, canonical.split()[0][1:]) is None:
        return  # typo / unregistered - nothing worth repeating later
    history = context.chat_data.setdefault('cmd_history', [])
    _history_push(history, canonical)
    name = canonical.split()[0][1:]
    if name in KILL_COMMANDS or name in LONG_COMMANDS or not message.chat_id:
        return
    job = activity.active(message.chat_id)
    if job is None:
        return
    await message.reply_text(
        f'Still working on /{job.name} ({activity.elapsed_text(job)}).\n'
        'Running this command now - /kill stops the long one.'
    )


async def cmd_again(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/again = newest command; /again 1-5 = pick from the last 5 different."""
    if not await authorize(update, context):
        return
    message = update.effective_message
    history = list(context.chat_data.get('cmd_history') or [])
    raw = context.args[0].strip().lower() if context.args else ''
    if raw in {'list', 'l', '?', '0'}:
        await send_text(message, _history_lines(history))
        return
    if not history:
        await send_text(
            message,
            'No commands to repeat yet - run a command first, then /again.',
        )
        return
    index = 1
    if raw:
        try:
            index = int(raw)
        except ValueError:
            await send_text(
                message,
                'Use /again, /again 1-5, or /again list.\n\n' + _history_lines(history),
            )
            return
        if not 1 <= index <= len(history):
            await send_text(message, f'Pick 1-{len(history)}.\n\n' + _history_lines(history))
            return
    text = history[index - 1]
    parts = text.split(maxsplit=1)
    handler = _find_command(context.application, parts[0][1:])
    if handler is None:
        await send_text(message, f'Cannot repeat {text} - command not registered.')
        return
    await send_text(message, f'Again #{index}: {text}')
    saved_text = message.text
    saved_args = list(context.args or [])
    with message._unfrozen():
        message.text = text
        context.args = parts[1].split() if len(parts) > 1 else []
        try:
            await handler.callback(update, context)
        finally:
            message.text = saved_text
            context.args = saved_args


async def ask_confirmation(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    label: str,
    run,
) -> None:
    store = _store(context)
    user = update.effective_user
    chat = update.effective_chat
    action = store.add(
        user_id=user.id if user else 0,
        chat_id=chat.id if chat else 0,
        label=label,
        run=run,
    )
    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton('Approve', callback_data=f'go:{action.token}'),
                InlineKeyboardButton('Cancel', callback_data=f'no:{action.token}'),
            ]
        ]
    )
    text = (
        'Confirmation required - this changes the system.\n\n'
        f'{label}\n\n'
        f'Valid for {store.ttl} seconds.'
    )
    await update.effective_message.reply_text(text, reply_markup=keyboard)


async def _handle_action_error(update: Update, exc: Exception) -> None:
    message = update.effective_message
    if message:
        await message.reply_text(f'Error: {exc}')


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await update.effective_message.reply_text('Ready. Send /help to see what I can do.')


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await send_text(update.effective_message, HELP_TEXT)


async def cmd_ls(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    config = _cfg(context)
    try:
        path = resolve_path(
            _raw_args(update.effective_message),
            base=_cwd(context, config),
            roots=config.workspace_roots,
            must_exist=True,
        )
        result = await asyncio.to_thread(actions.list_directory, path)
    except (SecurityError, actions.ActionError) as exc:
        await _handle_action_error(update, exc)
        return
    await send_result(update.effective_message, result)


async def cmd_cd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    config = _cfg(context)
    raw = _raw_args(update.effective_message)
    if not raw:
        context.chat_data['cwd'] = config.workspace_roots[0]
        await update.effective_message.reply_text(str(config.workspace_roots[0]))
        return
    try:
        path = resolve_path(
            raw, base=_cwd(context, config), roots=config.workspace_roots, must_exist=True
        )
    except SecurityError as exc:
        await _handle_action_error(update, exc)
        return
    if not path.is_dir():
        await update.effective_message.reply_text(f'Not a folder: {path}')
        return
    context.chat_data['cwd'] = path
    await update.effective_message.reply_text(f'Now in {path}')


async def cmd_pwd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    config = _cfg(context)
    await update.effective_message.reply_text(str(_cwd(context, config)))


async def cmd_info(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    config = _cfg(context)
    try:
        path = resolve_path(
            _raw_args(update.effective_message),
            base=_cwd(context, config),
            roots=config.workspace_roots,
            must_exist=True,
        )
        result = await asyncio.to_thread(actions.file_info, path)
    except (SecurityError, actions.ActionError) as exc:
        await _handle_action_error(update, exc)
        return
    await send_result(update.effective_message, result)


async def cmd_read(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    config = _cfg(context)
    raw = _raw_args(update.effective_message)
    if not raw:
        await update.effective_message.reply_text('Usage: /read <path>')
        return
    try:
        path = resolve_path(
            raw, base=_cwd(context, config), roots=config.workspace_roots, must_exist=True
        )
        result = await asyncio.to_thread(actions.read_file, path, config.read_max_lines)
    except (SecurityError, actions.ActionError) as exc:
        await _handle_action_error(update, exc)
        return
    await send_result(update.effective_message, result)


async def _content_from_reply(message: Message) -> tuple[str | None, object | None]:
    reply = message.reply_to_message
    if reply is None:
        return None, None
    if reply.text:
        return reply.text, None
    if reply.document:
        return None, reply.document
    return None, None


async def cmd_write(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    config = _cfg(context)
    message = update.effective_message
    path_raw, content = _split_path_and_content(_raw_args(message))
    if not path_raw:
        await message.reply_text(
            'Usage: /write <path> <text>\nOr reply to a message/file with /write <path>'
        )
        return

    try:
        path = resolve_path(path_raw, base=_cwd(context, config), roots=config.workspace_roots)
    except SecurityError as exc:
        await _handle_action_error(update, exc)
        return

    document = None
    if not content:
        content, document = await _content_from_reply(message)
    if not content and document is None:
        await message.reply_text('Nothing to write: give text or reply to a message.')
        return

    if document is not None:
        size = document.file_size or 0
        if size > actions.MAX_DOWNLOAD_BYTES:
            await message.reply_text(f'File is {actions.human_size(size)}, over the 20 MB limit.')
            return
        if path.exists():
            await ask_confirmation(
                update,
                context,
                f'Overwrite existing file with download: {path}',
                _make_download(context, document, path),
            )
            return
        await _run_and_send(update, _make_download(context, document, path))
        return

    if path.exists() and not path.is_dir():
        await ask_confirmation(
            update,
            context,
            f'Overwrite existing file: {path} ({path.stat().st_size} bytes '
            f'replaced by {len(content)} characters)',
            _make_write(path, content, append=False),
        )
        return
    if path.exists() and path.is_dir():
        await message.reply_text(f'That is a folder, use /append or another path: {path}')
        return
    await _run_and_send(update, _make_write(path, content, append=False))


async def cmd_append(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    config = _cfg(context)
    message = update.effective_message
    path_raw, content = _split_path_and_content(_raw_args(message))
    if not path_raw:
        await message.reply_text('Usage: /append <path> <text>')
        return
    if not content:
        content, _ = await _content_from_reply(message)
    if not content:
        await message.reply_text('Nothing to append: give text or reply to a message.')
        return
    try:
        path = resolve_path(path_raw, base=_cwd(context, config), roots=config.workspace_roots)
    except SecurityError as exc:
        await _handle_action_error(update, exc)
        return
    if path.exists() and path.is_dir():
        await message.reply_text(f'That is a folder: {path}')
        return
    await _run_and_send(update, _make_write(path, content, append=True))


def _make_write(path: Path, content: str, *, append: bool):
    async def _run() -> ActionResult:
        return await asyncio.to_thread(actions.write_file, path, content, append=append)

    return _run


def _make_download(context: ContextTypes.DEFAULT_TYPE, document, path: Path):
    async def _run() -> ActionResult:
        tg_file = await context.bot.get_file(document.file_id)
        data = bytes(await tg_file.download_as_bytearray())
        return await asyncio.to_thread(actions.save_download, path, data)

    return _run


async def _run_and_send(update: Update, run) -> None:
    try:
        result = await run()
    except (SecurityError, actions.ActionError) as exc:
        await _handle_action_error(update, exc)
        return
    await send_result(update.effective_message, result)


async def cmd_delete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    config = _cfg(context)
    raw = _raw_args(update.effective_message)
    if not raw:
        await update.effective_message.reply_text('Usage: /delete <path>')
        return
    try:
        path = resolve_path(
            raw, base=_cwd(context, config), roots=config.workspace_roots, must_exist=True
        )
    except SecurityError as exc:
        await _handle_action_error(update, exc)
        return
    if is_root_path(path, config.workspace_roots):
        await update.effective_message.reply_text(f'Refusing to delete a workspace root: {path}')
        return

    kind = 'folder and everything inside it' if path.is_dir() else 'file'
    label = f'Delete {kind}: {path}'

    async def _run() -> ActionResult:
        return await asyncio.to_thread(actions.delete_path, path, config.workspace_roots)

    await ask_confirmation(update, context, label, _run)


async def cmd_run(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    config = _cfg(context)
    command = _raw_args(update.effective_message)
    if not command:
        await update.effective_message.reply_text('Usage: /run <command>')
        return
    if not config.allow_shell:
        await update.effective_message.reply_text(
            'Shell access is disabled (set ALLOW_SHELL=true to enable it).'
        )
        return

    async def _run() -> ActionResult:
        return await asyncio.to_thread(actions.run_shell, command, config.shell_timeout)

    await ask_confirmation(update, context, f'Run shell command: {command}', _run)


async def cmd_search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    config = _cfg(context)
    query = _raw_args(update.effective_message)
    if not query:
        await update.effective_message.reply_text('Usage: /search <query>')
        return
    try:
        result = await asyncio.to_thread(actions.web_search, query, config.search_results)
    except actions.ActionError as exc:
        await _handle_action_error(update, exc)
        return
    await send_result(update.effective_message, result)


async def cmd_sysinfo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    config = _cfg(context)
    result = await asyncio.to_thread(actions.sys_info, config.workspace_roots)
    await send_result(update.effective_message, result)


async def cmd_disk(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    target = _raw_args(update.effective_message) or None
    await _run_intent(update, context, 'disk', target)


async def _run_intent(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    kind: str,
    target: str | None,
) -> None:
    config = _cfg(context)
    try:
        if kind == 'disk':
            result = await asyncio.to_thread(actions.disk_usage, target, config.workspace_roots)
        else:
            result = await asyncio.to_thread(actions.sys_info, config.workspace_roots)
    except actions.ActionError as exc:
        await _handle_action_error(update, exc)
        return
    await send_result(update.effective_message, result)


WINDOW_ACTION_ALIASES = {
    'max': 'maximize',
    'maximize': 'maximize',
    'maximise': 'maximize',
    'min': 'minimize',
    'minimize': 'minimize',
    'minimise': 'minimize',
    'restore': 'restore',
    'normal': 'restore',
    'focus': 'focus',
    'front': 'focus',
    'show': 'focus',
    'foreground': 'focus',
    'left': 'left',
    'right': 'right',
    'top': 'top',
    'bottom': 'bottom',
    'center': 'center',
    'centre': 'center',
    'snapleft': 'left',
    'snapright': 'right',
    'snaptop': 'top',
    'snapbottom': 'bottom',
    'snapcenter': 'center',
    'snapcentre': 'center',
}


async def _run_and_send_action(update: Update, func, *args) -> None:
    try:
        result = await asyncio.to_thread(func, *args)
    except actions.ActionError as exc:
        await _handle_action_error(update, exc)
        return
    await send_result(update.effective_message, result)


async def cmd_apps(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await _run_and_send_action(update, apps.list_windows_report)


async def cmd_win(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    message = update.effective_message
    parts = _raw_args(message).split(maxsplit=1)
    if len(parts) < 2:
        await message.reply_text(
            'Usage: /win <max|min|restore|focus|left|right|top|bottom|center> <app>\n'
            'Example: /win max comet   /win left notepad'
        )
        return
    action = WINDOW_ACTION_ALIASES.get(parts[0].lower())
    if action is None:
        await message.reply_text(
            'Unknown action. Use: max, min, restore, focus, left, right, top, bottom or center.'
        )
        return
    if action in apps.ARRANGE_ACTIONS:
        await _run_and_send_action(update, apps.arrange_window, action, parts[1])
    else:
        await _run_and_send_action(update, apps.control_window, action, parts[1])


async def cmd_open(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    name = _raw_args(update.effective_message)
    if not name:
        await update.effective_message.reply_text('Usage: /open <app>\nExample: /open notepad')
        return
    await _run_and_send_action(update, apps.open_application, name)


async def _close_flow(update: Update, context: ContextTypes.DEFAULT_TYPE, query: str) -> None:
    message = update.effective_message
    try:
        window = await asyncio.to_thread(apps.get_window, query)
    except actions.ActionError as exc:
        await _handle_action_error(update, exc)
        return

    label = f'Close window: {window.title} ({window.process})'

    async def _run() -> ActionResult:
        return await asyncio.to_thread(apps.close_window, query)

    await ask_confirmation(update, context, label, _run)


async def cmd_close(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    name = _raw_args(update.effective_message)
    if not name:
        await update.effective_message.reply_text(
            'Usage: /close <app>   e.g. /close notepad\nIt asks for approval before closing.'
        )
        return
    await _close_flow(update, context, name)


async def _send_screenshot(update: Update, query: str) -> None:
    message = update.effective_message
    try:
        result = await asyncio.to_thread(apps.screenshot, query)
    except actions.ActionError as exc:
        await _handle_action_error(update, exc)
        return
    path = result.document
    if path is None:
        await message.reply_text(result.text)
        return
    try:
        with path.open('rb') as handle:
            await message.reply_photo(photo=handle, caption=result.text)
    except BadRequest:
        with path.open('rb') as handle:
            await message.reply_document(document=handle, caption=result.text)


async def cmd_screenshot(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await _send_screenshot(update, _raw_args(update.effective_message))


async def cmd_tabs(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await _run_and_send_action(update, browser.list_tabs)


async def cmd_tab(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    raw = _raw_args(update.effective_message)
    if not raw.isdigit():
        await update.effective_message.reply_text(
            'Usage: /tab <number>\nUse /tabs to see the numbers.'
        )
        return
    await _run_and_send_action(update, browser.activate_tab, int(raw))


async def cmd_bopen(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    url = _raw_args(update.effective_message)
    if not url:
        await update.effective_message.reply_text(
            'Usage: /bopen <url>\nExample: /bopen https://example.com'
        )
        return
    await _run_and_send_action(update, browser.new_tab, url)


async def cmd_bstart(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    target = _raw_args(update.effective_message) or None
    label = (
        f'Restart {target or "the browser"} with remote debugging '
        '(it will close and reopen; your open tabs come back)'
    )

    async def _run() -> ActionResult:
        return await asyncio.to_thread(browser.enable_debugging, target)

    await ask_confirmation(update, context, label, _run)


async def cmd_readtab(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Read the visible text of the active tab (or tab number)."""
    if not await authorize(update, context):
        return
    raw = _raw_args(update.effective_message)
    number = int(raw) if raw.isdigit() else None
    await _run_and_send_action(update, browser.browser_read, number)


async def cmd_scanpage(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show title and URL of the active tab (or tab number)."""
    if not await authorize(update, context):
        return
    raw = _raw_args(update.effective_message)
    number = int(raw) if raw.isdigit() else None
    await _run_and_send_action(update, browser.browser_scan, number)


async def cmd_caps(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    text = await asyncio.to_thread(caps.format_capabilities)
    await send_text(update.effective_message, text)


_TASK_PATTERNS = (
    r'\b(?:start|begin|keep)\s+working\s+on\b',
    r'\bwork\s+on\b',
    r'\bimplement\b',
    r'\bbuild\b',
)


def _task_intent(text: str) -> str | None:
    "'start working on screenshot' -> 'screenshot' (only if a capability matches)."
    lower = text.lower()
    match = None
    for pattern in _TASK_PATTERNS:
        match = re.search(pattern, lower)
        if match:
            break
    if match is None:
        return None
    rest = lower[match.end() :]
    best = ''
    for row in caps.load_capabilities():
        if row.name and row.name in rest and len(row.name) > len(best):
            best = row.name
    return best or None


def _status_intent(text: str) -> bool:
    "'status every 20 min' / 'stop status' -> the status loop, not a search."
    lower = text.lower()
    if re.search(r'\bstatus\b', lower) is None:
        return False
    if re.search(r'\b(stop|off|disable|end)\b', lower):
        return True
    return re.search(r'\b20\b|\bevery\b|\bloop\b|\brepeat', lower) is not None


_SCREENSHOT_STRIP = {
    'of',
    'the',
    'my',
    'a',
    'an',
    'please',
    'now',
    'this',
    'that',
    'window',
    'screen',
    'full',
    'entire',
    'whole',
    'desktop',
    'picture',
    'shot',
}


def _screenshot_intent(text: str) -> str | None:
    "'screenshot comet' -> 'comet', plain 'screenshot' -> '' (full screen)."
    lower = text.lower()
    if _mentions(lower, HARD_SEARCH):
        return None
    match = re.search(
        r'\bscreen[\s-]?(?:shot|capture)\b|\bcapture (?:the )?(?:screen|display)\b',
        lower,
    )
    if match is None:
        return None
    rest = lower[match.end() :].strip()
    if re.search(r'\b(active|focused|foreground)\b', rest):
        return 'active'
    words = rest.split()
    while words and words[0] in _SCREENSHOT_STRIP:
        words.pop(0)
    return ' '.join(words).strip(' ?.,!')


def _schedule_status20(application) -> None:
    task = application.bot_data.get('status20_task')
    if task is not None and not task.done():
        task.cancel()
    application.bot_data.pop('status20_task', None)
    if statusloop.load_state().get('enabled'):
        application.bot_data['status20_task'] = application.create_task(_status20_loop(application))


async def _status20_loop(application) -> None:
    while True:
        await asyncio.sleep(statusloop.INTERVAL_SECONDS)
        state = statusloop.load_state()
        if not state.get('enabled') or not state.get('chat_id'):
            return
        try:
            await application.bot.send_message(
                chat_id=state['chat_id'], text=statusloop.format_status()
            )
        except TelegramError as exc:
            logger.warning('status20 send failed: %s', exc)


async def _apply_status20(update: Update, context: ContextTypes.DEFAULT_TYPE, arg: str) -> None:
    message = update.effective_message
    if set(arg.lower().split()) & {'off', 'stop', 'disable', 'end', 'no'}:
        statusloop.disable()
        _schedule_status20(context.application)
        await message.reply_text('20-minute status loop: OFF.')
        return
    statusloop.enable(update.effective_chat.id)
    _schedule_status20(context.application)
    await message.reply_text('20-minute status loop: ON\n\n' + statusloop.format_status())


async def cmd_status20(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await _apply_status20(update, context, _raw_args(update.effective_message))


async def cmd_health(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await send_text(update.effective_message, health.format_health_report())


async def cmd_health_json(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await send_text(update.effective_message, json.dumps(health.get_health_json(), indent=2))


async def cmd_outbox(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show outbox statistics: delivery rates, retries, latency."""
    if not await authorize(update, context):
        return
    stats = await asyncio.to_thread(outbox.get_stats)
    if 'error' in stats:
        await send_text(update.effective_message, f'OUTBOX STATS\nError: {stats["error"]}')
        return

    lines = [
        'OUTBOX STATISTICS',
        '',
        f'Total messages:     {stats["total"]}',
        f'Delivered:          {stats["delivered"]} ({stats["delivery_rate_percent"]:.1f}%)',
        f'Pending:            {stats["pending"]}',
        f'Failed (max retries): {stats["failed"]}',
        '',
        f'Avg attempts:       {stats["avg_attempts"]}',
        f'Retry rate:         {stats["retry_rate_percent"]:.1f}%',
        '',
        'Latency (delivered):',
        f'  Min:  {stats["latency_seconds"]["min_seconds"]:.2f}s',
        f'  Max:  {stats["latency_seconds"]["max_seconds"]:.2f}s',
        f'  Avg:  {stats["latency_seconds"]["avg_seconds"]:.2f}s',
        '',
        'Attempt distribution:',
    ]
    for attempts, count in sorted(stats['attempt_distribution'].items()):
        lines.append(f'  {attempts} attempt(s): {count}')

    await send_text(update.effective_message, '\n'.join(lines))


async def cmd_outbox_json(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Return outbox statistics as JSON."""
    if not await authorize(update, context):
        return
    stats = await asyncio.to_thread(outbox.get_stats)
    await send_text(update.effective_message, json.dumps(stats, indent=2))


async def cmd_signalreview(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await asyncio.to_thread(decision_engine.settle_outcomes)
    await send_text(update.effective_message, decision_engine.format_eod_report())


async def cmd_positions(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await asyncio.to_thread(decision_engine.settle_outcomes)
    await send_text(update.effective_message, decision_engine.format_positions())


async def _respond_to_signal_intent(message: Message, intent: str) -> None:
    await asyncio.to_thread(decision_engine.settle_outcomes)
    if intent == 'review':
        await send_text(message, decision_engine.format_eod_report())
        return
    if intent == 'positions':
        await send_text(message, decision_engine.format_positions())
        return
    if intent == 'analyze':
        alert = {
            'source': 'manual',
            'ts': datetime.now().astimezone().isoformat(timespec='seconds'),
            'text': message.text or '',
        }
        row = await asyncio.to_thread(decision_engine.evaluate_alert, alert)
        await send_text(message, decision_engine.format_decision(row))
        return
    row = await asyncio.to_thread(decision_engine.latest_decision)
    if row is None:
        await send_text(
            message,
            'No TradingBuddy alerts are recorded yet. Restart TradingBuddy and this '
            'assistant, then ask again after the next alert.',
        )
        return
    await send_text(message, decision_engine.format_decision(row))


def _resolve_capability(name: str) -> caps.Capability | None:
    wanted = name.lower().strip()
    rows = caps.load_capabilities()
    for row in rows:
        if row.name == wanted:
            return row
    partial = [row for row in rows if wanted and wanted in row.name]
    if len(partial) == 1:
        return partial[0]
    return None


async def _task_flow(update: Update, context: ContextTypes.DEFAULT_TYPE, arg: str) -> None:
    message = update.effective_message
    if not arg:
        pending = [row.name for row in caps.load_capabilities() if row.status == 'pending']
        await message.reply_text(
            'Usage: /task <capability>\nPending: ' + (', '.join(pending) if pending else 'none')
        )
        return
    row = _resolve_capability(arg)
    if row is None:
        await message.reply_text(f"No capability called '{arg}'. Send /caps for the exact names.")
        return
    if row.status == 'added':
        await message.reply_text(f"'{row.name}' is already added - nothing to do.")
        return
    if row.status == 'working':
        await message.reply_text(f"'{row.name}' is already being worked on.")
        return

    label = (
        f"Launch opencode to build '{row.name}'?\n"
        'It edits this project and may take up to 20 minutes '
        '(auto-approves its actions inside the project).'
    )

    async def _run() -> ActionResult:
        return await asyncio.to_thread(taskrun.run_capability_task, row.name)

    await ask_confirmation(update, context, label, _run)


async def cmd_task(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await _task_flow(update, context, _raw_args(update.effective_message))


# A network drop or a failed bootstrap can stop Telegram's poller while the
# process keeps running: the bot looks alive but answers nothing.  The watchdog
# puts polling back, and a network error is no longer reported as a failure.


async def _ensure_polling(application) -> bool:
    """Start polling again if the updater stopped. True when it restarted."""
    updater = getattr(application, 'updater', None)
    if updater is None or getattr(updater, 'running', False):
        return False
    try:
        await updater.start_polling(drop_pending_updates=False, allowed_updates=Update.ALL_TYPES)
    except Exception as exc:
        if 'Conflict' in str(exc):
            logger.warning('polling restart skipped: another getUpdates consumer holds the token')
        else:
            logger.exception('could not restart polling')
        return False
    logger.warning('polling had stopped - restarted it')
    return True


async def _polling_watchdog(application) -> None:
    while True:
        health.heartbeat('polling_watchdog')
        await asyncio.sleep(POLL_WATCHDOG_SECONDS)
        try:
            await _ensure_polling(application)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception('polling watchdog failed')
            health.record_error('polling_watchdog', 'polling watchdog failed')


async def on_post_init(application) -> None:
    _schedule_status20(application)
    health.start_persist_task(application)

    # Get the supervisor
    supervisor = application.bot_data.get('supervisor')

    # Define loop factories
    async def polling_watchdog_factory() -> None:
        await _polling_watchdog(application)

    async def signal_decision_factory() -> None:
        await _signal_decision_loop(application)

    async def learning_factory() -> None:
        await _learning_loop(application)

    async def momentum_factory() -> None:
        await _momentum_loop(application)

    async def outbox_drain_factory() -> None:
        await _outbox_drain_loop(application)

    async def system_metrics_factory() -> None:
        await _system_metrics_loop(application)

    async def retrain_factory() -> None:
        await _retrain_loop(application)

    async def natgas_hourly_trend_factory() -> None:
        chat_ids = sorted(load_config().allowed_user_ids)
        await nth.run_loop(application.bot, chat_ids)

    if supervisor:
        # Register all loops with the supervisor. heartbeat_timeout lets the
        # supervisor detect a loop that is hung on a blocking call (no
        # heartbeat) and restart it, not just one that crashed.
        supervisor.register(
            'polling_watchdog', polling_watchdog_factory,
            critical=True, heartbeat_timeout=180,
        )
        supervisor.register(
            'signal_decision', signal_decision_factory,
            critical=True, heartbeat_timeout=300,
        )
        supervisor.register(
            'learning', learning_factory,
            critical=False, heartbeat_timeout=180,
        )
        supervisor.register(
            'momentum', momentum_factory,
            critical=True, heartbeat_timeout=120,
        )
        supervisor.register(
            'outbox_drain', outbox_drain_factory,
            critical=True, heartbeat_timeout=120,
        )
        supervisor.register(
            'system_metrics', system_metrics_factory,
            critical=False, heartbeat_timeout=None,
        )
        supervisor.register(
            'retrain', retrain_factory,
            critical=False, heartbeat_timeout=None,
        )
        supervisor.register(
            'natgas_hourly_trend', natgas_hourly_trend_factory,
            critical=False, heartbeat_timeout=None,
        )

        # Mirror the registration into health so heartbeats are recorded and
        # /health + health_state.json reflect the live loops (the supervisor
        # path previously skipped this, leaving health_state.json empty).
        for name in (
            'polling_watchdog', 'signal_decision', 'learning',
            'momentum', 'outbox_drain', 'system_metrics', 'retrain',
            'natgas_hourly_trend',
        ):
            health.register_loop(name)

        # Start the supervisor (in the polling event loop)
        await supervisor.start_all()
        logger.info('Loop supervisor started')
    else:
        # Fallback: create tasks directly (legacy behavior)
        application.bot_data['polling_watchdog'] = application.create_task(
            _polling_watchdog(application)
        )
        health.register_loop('polling_watchdog', application.bot_data['polling_watchdog'])

        application.bot_data['signal_decision_task'] = application.create_task(
            _signal_decision_loop(application)
        )
        health.register_loop('signal_decision', application.bot_data['signal_decision_task'])

        application.bot_data['learning_task'] = application.create_task(_learning_loop(application))
        health.register_loop('learning', application.bot_data['learning_task'])

        application.bot_data['momentum_task'] = application.create_task(_momentum_loop(application))
        health.register_loop('momentum', application.bot_data['momentum_task'])

        application.bot_data['outbox_drain_task'] = application.create_task(
            _outbox_drain_loop(application)
        )
        health.register_loop('outbox_drain', application.bot_data['outbox_drain_task'])

        application.bot_data['system_metrics_task'] = application.create_task(
            _system_metrics_loop(application)
        )
        health.register_loop('system_metrics', application.bot_data['system_metrics_task'])

        application.bot_data['retrain_task'] = application.create_task(
            _retrain_loop(application)
        )
        health.register_loop('retrain', application.bot_data['retrain_task'])


async def _deliver(application, chat_id: int, text: str, key: str | None = None) -> str:
    """Send one alert through the outbox (retry-safe; direct send as fallback)."""
    return await outbox.deliver_async(application.bot, chat_id, text, key=key)


async def _outbox_drain_loop(application) -> None:
    """Retry any alert left pending by a Telegram/network blip or a restart."""
    while True:
        health.heartbeat('outbox_drain')
        try:
            await outbox.drain_async(application.bot, logger)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception('outbox drain failed')
            health.record_error('outbox_drain', 'outbox drain failed')
        await asyncio.sleep(outbox.DRAIN_SECONDS)


# Guards the heavy ingest+settle step so a slow cycle that gets cancelled by the
# supervisor (its asyncio.to_thread worker keeps running after cancellation) can
# never be re-submitted on top of itself. Without this, repeated stall-restarts
# pile up orphaned worker threads that all re-read the 3MB decisions file and
# re-run the per-alert backtest, contending for the GIL/DB until every cycle is
# slower than the heartbeat timeout and the loop freezes permanently.
_INGEST_LOCK = threading.Lock()


def _ingest_and_settle():
    """Run ingest+settle in one worker thread under a non-blocking lock.

    Returns ``(new_rows, updates)`` on success, or ``False`` if a previous
    (possibly orphaned) ingest is still running - in which case the caller skips
    this cycle instead of piling on more work. The lock is acquired and released
    entirely inside this worker thread, so a cancelled ``to_thread`` future does
    not release it while the underlying thread is still working.
    """
    if not _INGEST_LOCK.acquire(blocking=False):
        return False
    try:
        inbox = signals.read_inbox()
        new_rows = decision_engine.ingest_new_alerts(inbox)
        updates = decision_engine.settle_outcomes()
        return (new_rows, updates)
    finally:
        _INGEST_LOCK.release()


async def _signal_decision_loop(application) -> None:
    """Deliver one evidence-based suggestion for each new TradingBuddy alert."""
    import edge

    skip_since: float | None = None
    while True:
        health.heartbeat('signal_decision')
        try:
            result = await asyncio.to_thread(_ingest_and_settle)
            if result is False:
                # A previous ingest is still running; do not pile on. Skip this
                # cycle and try again shortly so the orphaned worker can finish.
                # If skipping persists, the lock holder is likely stuck (not just
                # slow): surface it so /health + logs catch a silent no-alert freeze.
                now = time.monotonic()
                if skip_since is None:
                    skip_since = now
                elif now - skip_since > 300:
                    health.record_error(
                        'signal_decision',
                        'ingest lock held >300s; worker may be stuck',
                    )
                    logger.error('signal_decision skipping: ingest lock held >300s (worker stuck?)')
                    skip_since = now
                await asyncio.sleep(15)
                continue
            skip_since = None
            new_rows, updates = result
            # Progress heartbeat: a cycle that is actively producing alerts must
            # not be mistaken for a hung loop and killed mid-delivery.
            health.heartbeat('signal_decision')
            config = application.bot_data['config']
            for row in new_rows:
                # Winner filter: matches carry the "*** WINNER FILTER MATCH ***"
                # header (added by format_decision).  Non-matching alerts are
                # still sent while edge.SUPPRESS_NON_MATCH is False; flip that
                # flag to True to send matching alerts only.
                try:
                    if not edge.should_deliver(row):
                        continue
                    message = decision_engine.format_decision(row)
                    for chat_id in config.allowed_user_ids:
                        await _deliver(application, chat_id, message)
                except Exception:
                    logger.exception('failed to format/deliver alert %s', row.get('id'))
                    health.record_error('signal_decision', f'alert {row.get("id")} format/deliver failed')
                # Separate mathematical micro-trend alert (isolated parallel track).
                # Unique outbox key -> delivered as its own message, never merged
                # with or deduped against the existing decision alert.
                try:
                    if row.get('math_fired') and row.get('math_alert_tag'):
                        math_msg = (
                            '*** MATH MICROTREND ALERT (parallel track) ***\n'
                            f'{row.get("math_alert_tag")}\n'
                            f'Signal time: {row.get("ts")} | Entry price: {row.get("entry") if row.get("entry") is not None else row.get("current")}\n'
                            f'er8={row.get("math_er8")} vel_z={row.get("math_vel_z")} '
                            f'rvol8={row.get("math_rvol8")} v_hat={row.get("math_vel_hat")} '
                            f'a_hat={row.get("math_accel_hat")}\n'
                            f'Expected move: {row.get("math_expected_move_pts")} pts | '
                            f'Exit bar: {row.get("math_exit_bar")} | '
                            f'Confidence: {row.get("math_confidence"):.0%}'
                        )
                        # best-effort exit price if entry known
                        try:
                            _entry = row.get('entry') if row.get('entry') is not None else row.get('current')
                            _exp = row.get('math_expected_move_pts')
                            _sig = row.get('math_signal')
                            if _entry is not None and _exp is not None:
                                _exit = (_entry + _exp) if _sig == 'BUY' else (_entry - _exp)
                                math_msg = math_msg + f'\nExit price (target): {_exit:.2f}'
                        except Exception:
                            pass
                        for chat_id in config.allowed_user_ids:
                            await _deliver(
                                application, chat_id, math_msg,
                                key=f'math-{row.get("id")}',
                            )
                except Exception:
                    logger.exception('failed to deliver math alert %s', row.get('id'))
                    health.record_error('signal_decision', f'math alert {row.get("id")} failed')
                # Separate high-confidence WIN TRADE alert (win-only filter).
                # Unique outbox key -> its own message, never merged/deduped.
                try:
                    if decision_engine.is_win_trade(row):
                        win_msg = decision_engine.format_win_trade(row)
                        for chat_id in config.allowed_user_ids:
                            await _deliver(
                                application, chat_id, win_msg,
                                key=f'wintrade-{row.get("id")}',
                            )
                except Exception:
                    logger.exception('failed to deliver win-trade alert %s', row.get('id'))
                    health.record_error('signal_decision', f'win-trade alert {row.get("id")} failed')
                health.heartbeat('signal_decision')
            for row in updates:
                try:
                    message = decision_engine.format_position_update(row)
                    for chat_id in config.allowed_user_ids:
                        await _deliver(application, chat_id, message)
                except Exception:
                    logger.exception('failed to deliver position update %s', row.get('id'))
                    health.record_error('signal_decision', f'position update {row.get("id")} failed')
                health.heartbeat('signal_decision')
            if updates:
                await _maybe_remine_winner_filter(application)
            if decision_engine.eod_report_due():
                report = decision_engine.format_eod_report()
                for chat_id in config.allowed_user_ids:
                    await _deliver(application, chat_id, report)
                decision_engine.mark_eod_report_sent()
        except TelegramError as exc:
            logger.warning('signal decision notification failed: %s', exc)
        except Exception:
            logger.exception('signal decision loop failed')
            health.record_error('signal_decision', 'signal decision loop failed')
        await asyncio.sleep(15)


async def _retrain_loop(application) -> None:
    """Retrain the win-probability model off the alert hot path.

    Kept in its own non-critical loop so a multi-minute XGBoost fit can never
    block (or get killed mid-write by the stall detector, corrupting the model
    files) the decision loop that actually delivers alerts. ensure_trained
    self-throttles to ``predictor.retrain_minutes``.
    """
    while True:
        health.heartbeat('retrain')
        try:
            await asyncio.to_thread(decision_engine.predictor.ensure_trained)
            import predictor_xgb as predictor_ml
            await asyncio.to_thread(predictor_ml.ensure_trained)
            import conformal
            await asyncio.to_thread(conformal.ensure_calibrated)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception('predictor retrain failed')
            health.record_error('retrain', 'predictor retrain failed')
        await asyncio.sleep(60)


async def _maybe_remine_winner_filter(application) -> None:
    """Re-mine the winner filter once enough new alerts have settled.

    The miner runs by itself every REMINE_AFTER new settled alerts, so the
    stored-signal history and the live stream keep feeding the gate without an
    `/edge update`.  The first time a condition clears the gate the user is
    told in chat - that is the moment matching alerts start carrying the
    '*** WINNER FILTER MATCH ***' header.
    """
    import edge

    rows = await asyncio.to_thread(decision_engine._read_rows)
    settled = len(edge.training_rows(rows))
    model = edge.load_model()
    if settled < (model.get('live_samples') or 0) + edge.REMINE_AFTER:
        return
    had_conditions = len(model.get('conditions') or [])
    try:
        new_model = await asyncio.to_thread(edge.update)
    except Exception:
        logger.exception('winner filter re-mine failed')
        return
    found = new_model.get('conditions') or []
    if not found or had_conditions:
        return
    lines = [
        'WINNER FILTER IS ON - conditions confirmed on '
        f'{new_model.get("samples", 0)} settled alerts:'
    ]
    for cond in found:
        lines.append(f'  {cond["win_rate"]:.0%} ({cond["samples"]}) {cond["label"]}')
    lines.append(
        "Matching alerts now carry the '*** WINNER FILTER MATCH ***' header "
        '(/edge shows the full gate).'
    )
    config = application.bot_data['config']
    for chat_id in config.allowed_user_ids:
        try:
            await _deliver(application, chat_id, '\n'.join(lines))
        except TelegramError as exc:
            logger.warning('winner filter notice failed: %s', exc)


# Non-blocking guard for the learning cycle, mirroring _INGEST_LOCK: a cycle that
# gets cancelled by the stall detector leaves its asyncio.to_thread worker running
# (cancellation frees the coroutine, not the thread). Without this, repeated
# stall-restarts pile up orphaned workers that each hold a DB connection, exhaust
# the pool and wedge every other loop. Acquired/released inside the worker thread.
_LEARNING_LOCK = threading.Lock()


def _learning_cycle():
    """Run one learning cycle in a worker thread; False if one is still running."""
    if not _LEARNING_LOCK.acquire(blocking=False):
        return False
    try:
        pending = learning.pending_sync()
        matches = learning.check_new_candles()
        if matches:
            learning.track_matches(matches)
        learning.settle_tracks()
        note = learning.sync_note(pending)
        return (matches, note)
    finally:
        _LEARNING_LOCK.release()


async def _learning_loop(application) -> None:
    """Match learned rules against new candles and nudge about unread files.

    Learning itself is manual: /learn reads the folder, and the model only runs
    from that command (or from a retry it triggers). This loop never calls the
    model - it matches candles and posts a one-off "run /learn" note when a file
    is waiting. Matches are info-only: they never reach the decision matrix or
    the trade sequencing, but every directional match opens its own paper track
    (2/3/4pt vs a 1.5pt stop) that /ltrack reports.
    """
    while True:
        health.heartbeat('learning')
        try:
            result = await asyncio.to_thread(_learning_cycle)
            if result is False:
                # Previous cycle still running; skip rather than pile on.
                await asyncio.sleep(60)
                continue
            matches, note = result
            config = application.bot_data['config']
            if note:
                for chat_id in config.allowed_user_ids:
                    await _deliver(application, chat_id, note)
            for match in matches:
                text = learning.format_match(match)
                for chat_id in config.allowed_user_ids:
                    await _deliver(application, chat_id, text)
        except TelegramError as exc:
            logger.warning('learning notification failed: %s', exc)
        except Exception:
            logger.exception('learning loop failed')
            health.record_error('learning', 'learning loop failed')
        await asyncio.sleep(60)


_acked_chats: set[int] = set()
_kalman_shift_active: set[str] = set()

# Non-blocking guard for the momentum cycle, mirroring _INGEST_LOCK: a cycle that
# gets cancelled by the stall detector leaves its asyncio.to_thread worker running
# (cancellation frees the coroutine, not the thread). Without this, repeated
# stall-restarts pile up orphaned workers that each hold a DB connection, exhaust
# the pool and wedge every other loop. Acquired/released inside the worker thread.
_MOMENTUM_LOCK = threading.Lock()


def _momentum_cycle():
    """Run one momentum cycle in a worker thread; False if one is still running.

    All DB / file work happens here (off the event loop). Delivery is done by the
    caller from the returned bundle so a slow cycle never blocks the loop's
    heartbeat and a cancelled cycle cannot pile up on top of a running one.
    """
    import strategy_watch
    import champion_watch

    if not _MOMENTUM_LOCK.acquire(blocking=False):
        return False
    try:
        events = momentum.check()
        if events:
            momentum.track_pairs(events)
        momentum.settle_tracks()
        early = momentum.early_check()
        note = strategy_watch.session_check()
        if note:
            strategy_watch.mark_notified()
        champion_notes = champion_watch.check_champions()
        # Periodic Kalman filter update with live price (keeps innov_z fresh
        # between alert ingestions so regime-shift detection does not go stale)
        try:
            quote = momentum.get_live_price()
            if quote:
                kalman.update_kalman(quote['symbol'], '5m', quote['price'])
        except Exception:
            logger.exception('kalman periodic update failed')
        # Kalman regime-shift detection (info-only, debounced per symbol/timeframe)
        shifts: list[str] = []
        try:
            mgr = kalman.get_kalman_manager()
            for symbol, timeframe, z in mgr.get_all_regime_shifts(threshold=2.0):
                key = f'{symbol}|{timeframe}'
                if abs(z) > 2.0 and key not in _kalman_shift_active:
                    _kalman_shift_active.add(key)
                    direction = 'up' if z > 0 else 'down'
                    shifts.append(
                        f'KALMAN REGIME SHIFT ({symbol} {timeframe}): '
                        f'innovation z={z:.2f} — market character changing ({direction})'
                    )
                elif abs(z) <= 2.0 and key in _kalman_shift_active:
                    _kalman_shift_active.discard(key)
                    shifts.append(
                        f'KALMAN REGIME STABLE ({symbol} {timeframe}): '
                        f'innovation z={z:.2f} — regime shift ended'
                    )
        except Exception:
            logger.exception('kalman regime shift check failed')
        return (events, early, note, shifts, champion_notes)
    finally:
        _MOMENTUM_LOCK.release()


async def _momentum_loop(application) -> None:
    """Alert when two above-average candles close in the same direction.

    Info only - never fed to the decision matrix - but every pair opens its own
    paper track (1.5/2/2.5pt against a 1.5pt stop) that /ptrack scores.  The
    state file keeps the last few days of pair keys so a restart or a re-read
    of the same candle cannot post the same pair twice.

    While the second candle is still forming, `early_check` posts one EARLY
    WATCH as soon as the live price has moved in the first candle's direction
    by at least the average body - so the pair can be looked at before it
    closes.  Volume is only known at the close, so the early message never
    claims it and opens no track; the close alert still owns both.

    The loop wakes every `momentum.POLL_SECONDS` (15s) rather than once a
    minute: the writer inserts a finished bar ~11-20s after the boundary, so
    a blind 60s tick put the pair alert up to a minute after the close.  The
    early watch still needs an intra-candle price, which this feed does not
    write - `market_status.close` only carries the last closed bar's close,
    so it stays silent until a live quote lands there.

    The same cycle carries the strategy forward check: after the 23:30
    close `strategy_watch.session_check` runs at most once a day, appends
    the result to signals/strategy_history.jsonl, and returns a message
    only on the first run that clears the pre-registered bar - posted
    here, then marked so it can never repeat.
    """
    while True:
        health.heartbeat('momentum')
        try:
            result = await asyncio.to_thread(_momentum_cycle)
            if result is False:
                # Previous cycle still running; skip rather than pile on.
                await asyncio.sleep(momentum.POLL_SECONDS)
                continue
            events, early, note, shifts, champion_notes = result
            config = application.bot_data['config']
            if events:
                for event in events:
                    text = momentum.format_alert(event)
                    for chat_id in config.allowed_user_ids:
                        await _deliver(application, chat_id, text)
            for event in early:
                text = momentum.format_early(event)
                for chat_id in config.allowed_user_ids:
                    await _deliver(application, chat_id, text)
            if note:
                for chat_id in config.allowed_user_ids:
                    await _deliver(application, chat_id, note)
            for text in champion_notes:
                for chat_id in config.allowed_user_ids:
                    await _deliver(application, chat_id, text)
            for text in shifts:
                for chat_id in config.allowed_user_ids:
                    await _deliver(application, chat_id, text)
        except TelegramError as exc:
            logger.warning('momentum notification failed: %s', exc)
        except Exception:
            logger.exception('momentum loop failed')
            health.record_error('momentum', 'momentum loop failed')
        await asyncio.sleep(momentum.POLL_SECONDS)


async def _system_metrics_loop(application) -> None:
    """Collect and update system metrics (memory, CPU, active users)."""
    try:
        import psutil
    except ImportError:
        # psutil is missing: the loop cannot collect metrics. Record a degraded
        # state so /health and health_state.json show it is disabled rather than
        # appearing healthy while doing nothing. Keep heartbeating so the
        # supervisor does not restart it endlessly.
        logger.warning('system metrics loop disabled: psutil not installed')
        health.record_error('system_metrics', 'disabled: psutil not installed')
        while True:
            health.heartbeat('system_metrics')
            await asyncio.sleep(60)

    process = psutil.Process()
    active_users: set[int] = set()
    last_reset = time.monotonic()

    while True:
        health.heartbeat('system_metrics')
        try:
            now = time.monotonic()
            # Reset active users every 5 minutes
            if now - last_reset > 300:
                active_users.clear()
                last_reset = now

            # Update memory and CPU
            mem_info = process.memory_info()
            cpu_percent = process.cpu_percent(interval=None)

            # Update metrics
            try:
                from metrics import update_system_metrics, METRICS_AVAILABLE

                if METRICS_AVAILABLE:
                    update_system_metrics(
                        memory_bytes=mem_info.rss,
                        cpu_percent=cpu_percent,
                        active_users=len(active_users),
                    )
            except ImportError:
                pass

        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception('system metrics collection failed')
            health.record_error('system_metrics', 'system metrics collection failed')
        await asyncio.sleep(60)  # Collect every minute


def _signal_reader_will_run() -> bool:
    """True when the second reader process is the inbox writer (token set and valid)."""
    token = os.getenv('SIGNAL_BOT_TOKEN', '').strip()
    return bool(token) and token != os.getenv('TELEGRAM_BOT_TOKEN', '').strip()


async def _handle_channel_post(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Channels are a silent signal inbox too: record, never reply, never search."""
    message = update.effective_message
    chat = update.effective_chat
    text = (message.text or '').strip() if message else ''
    if chat is None or not text:
        return
    if _signal_reader_will_run():
        return  # the second reader process owns the inbox while configured
    scope = signals.parse_chat_id(os.getenv('SIGNAL_CHAT_ID', ''))
    if scope == 0:
        logger.warning('channel post ignored: SIGNAL_CHAT_ID is not set')
        return
    if chat.id != scope:
        logger.info('channel post ignored (scope) chat=%s', chat.id)
        return
    sender = update.effective_user.id if update.effective_user else 0
    await asyncio.to_thread(signals.record_inbox, chat.id, sender, text)
    logger.info('channel post recorded chat=%s chars=%d', chat.id, len(text))


async def _handle_group_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Groups are a silent signal inbox: store, never reply, never search."""
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    text = (message.text or '').strip() if message else ''
    if not text or chat is None:
        return
    config = _cfg(context)
    if not user or user.id not in config.allowed_user_ids:
        logger.info(
            'group message ignored (unauthorized) chat=%s user=%s',
            chat.id,
            user.id if user else 0,
        )
        return
    await asyncio.to_thread(signals.record_inbox, chat.id, user.id, text)
    lowered = text.lower()
    if chat.id not in _acked_chats and (lowered == 'test' or lowered.startswith('test ')):
        _acked_chats.add(chat.id)
        await message.reply_text(
            'signal inbox ready.\n'
            f'I am recording messages from this group (chat {chat.id}) '
            'into signals/inbox.jsonl - silently from now on.'
        )


async def on_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log membership changes; guide the owner right after the bot is added."""
    change = update.my_chat_member
    if change is None:
        return
    old = change.old_chat_member.status
    new = change.new_chat_member.status
    chat = change.chat
    logger.info(
        'membership change: chat=%s type=%s %r -> %r by=%s',
        chat.id,
        chat.type,
        old,
        new,
        change.from_user.id if change.from_user else '?',
    )
    joined = old in {'left', 'kicked'} and new in {
        'member',
        'administrator',
        'restricted',
    }
    if not joined:
        return
    config = _cfg(context)
    adder = change.from_user.id if change.from_user else 0
    if adder not in config.allowed_user_ids:
        return
    if chat.type == 'channel':
        # Never post guidance into a channel (subscribers would see it):
        # DM the owner instead.
        try:
            await context.bot.send_message(
                chat_id=adder,
                text=(
                    f'Joined the channel {chat.id}.\n'
                    'I will record its posts into signals/inbox.jsonl - '
                    'silently, never posting in the channel.\n'
                    'Post your next signal and tell me to check the inbox.'
                ),
            )
        except Exception as exc:
            logger.info('channel guidance DM failed: %s', exc)
        return
    if chat.type not in {'group', 'supergroup'}:
        return
    await context.bot.send_message(
        chat_id=chat.id,
        text=(
            'signal reader attached.\n'
            'If I stay silent on messages here, my privacy mode is still on: '
            'BotFather -> /setprivacy -> @jioneobot -> Disable '
            '(or make me an admin of this group).\n'
            "Then send 'test' here to confirm."
        ),
    )


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat = update.effective_chat
    if chat is not None and chat.type == 'channel':
        await _handle_channel_post(update, context)
        return
    if chat is not None and chat.type in ('group', 'supergroup'):
        await _handle_group_message(update, context)
        return
    if not await authorize(update, context):
        return
    config = _cfg(context)
    text = (update.effective_message.text or '').strip()
    if not text:
        return

    if context.chat_data.get('typing_mode'):
        await _type_into_active(update, context, text)
        return

    query = _forced_query(text)
    if query is None:
        help_answer = _help_intent(text)
        if help_answer is not None:
            await send_text(update.effective_message, help_answer)
            return

        chat_kind = _chat_intent(text)
        if chat_kind is not None:
            if chat_kind in ('again', 'whatlast'):
                await _repeat_last(update, context, chat_kind)
            else:
                await send_text(update.effective_message, _chat_reply(chat_kind))
            return

        if _STEP_SPLIT.search(text):
            raw_steps = _split_steps(text)
            if len(raw_steps) >= 2:
                _remember(context, 'multistep', raw_steps, f'multi-step ({len(raw_steps)} steps)')
                await _run_multistep(update, context, raw_steps)
                return

        page_nav = _page_nav_intent(text)
        if page_nav is not None:
            _remember(
                context,
                'page_nav',
                page_nav,
                f'page nav {page_nav[0]}' + (f' {page_nav[1]}' if page_nav[1] else ''),
            )
            await _run_page_nav(update, context, page_nav)
            return

        if _looks_like_path(text):
            try:
                path = resolve_path(text, base=_cwd(context, config), roots=config.workspace_roots)
            except SecurityError as exc:
                await _handle_action_error(update, exc)
                return
            if path.exists():
                try:
                    result = await asyncio.to_thread(
                        actions.list_directory if path.is_dir() else actions.file_info,
                        path,
                    )
                except actions.ActionError as exc:
                    await _handle_action_error(update, exc)
                    return
                if path.is_dir():
                    _remember(context, 'list', str(path), f'list {path}')
                await send_result(update.effective_message, result)
                return

        folder = _list_intent(text)
        if folder is not None:
            try:
                path = resolve_path(
                    folder,
                    base=_cwd(context, config),
                    roots=config.workspace_roots,
                    must_exist=True,
                )
                result = await asyncio.to_thread(actions.list_directory, path)
            except (SecurityError, actions.ActionError) as exc:
                await _handle_action_error(update, exc)
                return
            _remember(context, 'list', str(path), f'list {path}')
            await send_result(update.effective_message, result)
            return

        reveal_raw = _reveal_intent(text)
        if reveal_raw is not None:
            _remember(context, 'reveal', reveal_raw, 'reveal in Explorer')
            await _reveal_flow(update, context, reveal_raw)
            return

        menu_app = _app_menu_intent(text)
        if menu_app is not None:
            await _send_app_menu(update, menu_app)
            return

        app_action = await asyncio.to_thread(_app_intent, text)
        if app_action is not None:
            action, app = app_action
            _remember(context, 'app', app_action, f'{action} {app}')
            if action == 'close':
                await _close_flow(update, context, app)
                return
            if action == 'open':
                await _run_and_send_action(update, apps.open_application, app)
            elif action in apps.ARRANGE_ACTIONS:
                await _run_and_send_action(update, apps.arrange_window, action, app)
            else:
                await _run_and_send_action(update, apps.control_window, action, app)
            return

        task_cap = _task_intent(text)
        if task_cap is not None:
            await _task_flow(update, context, task_cap)
            return

        if _status_intent(text):
            await _apply_status20(update, context, text)
            return

        day_raw = _day_report_intent(text)
        if day_raw is not None and _signal_intent(text) != 'chart':
            await _alert_report_flow(update, day_raw)
            return

        alert_kind = _alert_intent(text)
        if alert_kind == 'stats':
            await _alert_stats_flow(update, text)
            return
        if alert_kind == 'opportunity':
            await _opportunity_flow(update, '')
            return

        signal_intent = _signal_intent(text)
        if signal_intent is not None:
            if signal_intent == 'chart':
                await _signal_chart_flow(update, text, use_window=False)
                return
            await _respond_to_signal_intent(update.effective_message, signal_intent)
            return

        shot_query = _screenshot_intent(text)
        if shot_query is not None:
            _remember(context, 'shot', shot_query, 'screenshot')
            await _send_screenshot(update, shot_query)
            return

        intent = _system_intent(text)
        if intent is not None:
            _remember(
                context,
                'system',
                intent,
                f'{intent[0]} {intent[1] or ""}'.strip(),
            )
            await _run_intent(update, context, intent[0], intent[1])
            return
        query = text

    _remember(context, 'search', query, f'search {query!r}')
    try:
        result = await asyncio.to_thread(actions.web_search, query, config.search_results)
    except actions.ActionError as exc:
        await _handle_action_error(update, exc)
        return
    await send_result(update.effective_message, result)


async def on_decision(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None or not query.data:
        return
    await query.answer()

    config = _cfg(context)
    store = _store(context)
    user = query.from_user
    if user is None or user.id not in config.allowed_user_ids:
        await _safe_edit(query, 'Unauthorized.')
        return

    decision, _, token = query.data.partition(':')
    action, reason = store.take(token, user.id)
    if action is None:
        await _safe_edit(query, f'Request {reason}.')
        return
    if decision != 'go':
        await _safe_edit(query, f'CANCELLED\n{action.label}')
        return

    await _safe_edit(query, f'APPROVED - running\n{action.label}')
    try:
        result = await action.run()
    except (SecurityError, actions.ActionError) as exc:
        await _safe_edit(query, f'FAILED\n{action.label}')
        if isinstance(query.message, Message):
            await query.message.reply_text(f'Error: {exc}')
        return
    except Exception:
        logger.exception('action failed: %s', action.label)
        await _safe_edit(query, f'FAILED\n{action.label}')
        if isinstance(query.message, Message):
            await query.message.reply_text(
                'Error: unexpected failure, see the bot console for details.'
            )
        return

    await _safe_edit(query, f'DONE\n{action.label}')
    if isinstance(query.message, Message):
        await send_result(query.message, result)
    else:
        await _safe_edit(query, f'DONE\n{action.label}\n\n{result.text}')


async def _resolve_document(update, context, arg: str) -> Path | None:
    config = _cfg(context)
    arg = arg.strip()
    if not arg:
        return None
    if arg.isdigit():
        matches = context.chat_data.get('doc_matches', [])
        index = int(arg) - 1
        if 0 <= index < len(matches):
            return matches[index]
        return None
    matches = await asyncio.to_thread(documents.search_documents, arg, config.workspace_roots)
    context.chat_data['doc_matches'] = matches
    return matches[0] if matches else None


async def cmd_finddoc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    config = _cfg(context)
    query = _raw_args(update.effective_message)
    if not query:
        await update.effective_message.reply_text('Usage: /finddoc <name>')
        return
    matches = await asyncio.to_thread(documents.search_documents, query, config.workspace_roots)
    context.chat_data['doc_matches'] = matches
    if not matches:
        await update.effective_message.reply_text(f'No documents found for: {query}')
        return
    lines = [f"Documents matching '{query}':", '']
    for index, path in enumerate(matches, start=1):
        lines.append(f'{index}. {path}')
    lines.append('')
    lines.append('Open: /docopen <number or name>')
    lines.append('Read: /doc <number or name> [page|next|prev]')
    await send_text(update.effective_message, '\n'.join(lines))


async def cmd_docopen(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    arg = _raw_args(update.effective_message)
    path = await _resolve_document(update, context, arg)
    if path is None:
        await update.effective_message.reply_text(
            'No matching document. Use /finddoc <name> first.'
        )
        return
    await asyncio.to_thread(documents.open_document, path)
    context.chat_data['last_doc'] = str(path)
    context.chat_data['last_page'] = 1
    await update.effective_message.reply_text(
        f'Opened: {path}\nRead it here with /doc {path.name} [page]'
    )


async def cmd_doc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    raw = _raw_args(update.effective_message)
    if not raw:
        await update.effective_message.reply_text('Usage: /doc <name or number> [page|next|prev]')
        return
    tokens = raw.split()
    page_token = None
    if len(tokens) > 1 and (
        tokens[-1].isdigit() or tokens[-1].lower() in {'next', 'prev', 'n', 'p'}
    ):
        page_token = tokens.pop()
    name = ' '.join(tokens)
    path = await _resolve_document(update, context, name)
    if path is None:
        await update.effective_message.reply_text(
            'No matching document. Use /finddoc <name> first.'
        )
        return

    last_page = int(context.chat_data.get('last_page', 1) or 1)
    if page_token is None:
        page = 1
    elif page_token.isdigit():
        page = int(page_token)
    elif page_token.lower() in {'next', 'n'}:
        page = last_page + 1
    else:
        page = max(1, last_page - 1)

    result = await asyncio.to_thread(documents.read_document, path, page)
    context.chat_data['last_doc'] = str(path)
    # Keep the requested page even if read_document clamped it.
    context.chat_data['last_page'] = page
    await send_text(update.effective_message, result.text)


async def cmd_docnext(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    path_raw = context.chat_data.get('last_doc')
    if not path_raw:
        await update.effective_message.reply_text('No document is open. Use /doc <name> first.')
        return
    path = Path(path_raw)
    page = int(context.chat_data.get('last_page', 1) or 1) + 1
    result = await asyncio.to_thread(documents.read_document, path, page)
    context.chat_data['last_page'] = page
    await send_text(update.effective_message, result.text)


async def cmd_docprev(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    path_raw = context.chat_data.get('last_doc')
    if not path_raw:
        await update.effective_message.reply_text('No document is open. Use /doc <name> first.')
        return
    path = Path(path_raw)
    page = max(1, int(context.chat_data.get('last_page', 1) or 1) - 1)
    result = await asyncio.to_thread(documents.read_document, path, page)
    context.chat_data['last_page'] = page
    await send_text(update.effective_message, result.text)


async def cmd_chartdecision(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    raw = _raw_args(update.effective_message)
    tokens = raw.split()
    as_of = None
    date_part = None
    window_parts = []
    for token in tokens:
        if re.match(r'^\d{4}-\d{2}-\d{2}$', token):
            date_part = token
            continue
        if (
            ':' in token
            or '.' in token
            and any(ch.isdigit() for ch in token)
            and len(token) <= 8
            and not token.lower().endswith(('.png', '.jpg', '.jpeg'))
        ):
            # Accept HH:MM / HH.MM / HHMM style time tokens.
            candidate = token.replace('.', ':')
            if candidate.isdigit() and len(candidate) in (3, 4):
                candidate = f'{candidate[:-2]}:{candidate[-2:]}'
            if ':' in candidate:
                as_of = candidate
            elif token.lower() not in {'time', 'at', 'now'}:
                window_parts.append(token)
        elif token.lower() not in {'time', 'at', 'now'}:
            window_parts.append(token)
    if date_part and as_of:
        as_of = f'{date_part} {as_of}'
    query = ' '.join(window_parts).strip() or 'active'
    result = await asyncio.to_thread(apps.screenshot, query)
    path = result.document
    if path is not None and path.exists():
        try:
            with path.open('rb') as handle:
                await update.effective_message.reply_photo(photo=handle, caption='Chart screenshot')
        except BadRequest:
            with path.open('rb') as handle:
                await update.effective_message.reply_document(document=handle, caption=result.text)
    else:
        await update.effective_message.reply_text(result.text)
    suggestion = await asyncio.to_thread(decision_engine.chart_decision_suggestion, as_of)
    await send_text(update.effective_message, suggestion)


def _shot_chart(window: str | None):
    """Screenshot the chart window (comet by default, else the active one)."""
    query = (window or '').strip() or 'comet'
    try:
        return apps.screenshot(query)
    except actions.ActionError:
        if query.lower() != 'comet':
            raise
        return apps.screenshot('active')


async def _signal_chart_flow(update: Update, raw: str, use_window: bool = True) -> None:
    """Pick the stored signal, capture the chart, ask vision if price followed."""
    message = update.effective_message
    day, window = signal_chart.parse_args(raw)
    if not use_window:
        window = None
    row = await asyncio.to_thread(signal_chart.pick_signal, day)
    if row is None:
        await send_text(
            message,
            'No stored signal found'
            + (f' for {day}' if day else ' yet')
            + '. A TradingBuddy alert has to be recorded first '
            '(ask /signalreview to see what is stored).',
        )
        return
    summary = await asyncio.to_thread(signal_chart.summarize, row)
    await send_text(message, 'STORED SIGNAL\n' + summary)
    try:
        result = await asyncio.to_thread(_shot_chart, window)
    except actions.ActionError as exc:
        await _handle_action_error(update, exc)
        return
    image = result.document
    if image is None:
        await message.reply_text(result.text)
        return
    try:
        with image.open('rb') as handle:
            await message.reply_photo(photo=handle, caption=result.text)
    except BadRequest:
        with image.open('rb') as handle:
            await message.reply_document(document=handle, caption=result.text)
    await message.reply_text('Vision check running - up to about a minute...')
    try:
        answer = await asyncio.to_thread(signal_chart.analyze, image, row)
    except actions.ActionError as exc:
        await _handle_action_error(update, exc)
        return
    await send_text(message, answer)


async def _alert_report_flow(update: Update, raw: str) -> None:
    """Settle one day (or a range) from TradingBuddy candles, then report."""
    message = update.effective_message
    await asyncio.to_thread(decision_engine.settle_outcomes)
    report = await asyncio.to_thread(decision_engine.format_alert_report, raw)
    await send_text(message, report)


async def cmd_alertreport(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await _alert_report_flow(update, _raw_args(update.effective_message))


async def _send_alert_stats(message: Message, days: int) -> None:
    text = await asyncio.to_thread(alert_stats.format_family_stats, days)
    await send_text(message, text)


async def _alert_stats_flow(update: Update, raw: str) -> None:
    await asyncio.to_thread(decision_engine.settle_outcomes)
    days = 7
    for token in (raw or '').split():
        if token.isdigit() and 1 <= int(token) <= 90:
            days = int(token)
            break
    await _send_alert_stats(update.effective_message, days)


async def cmd_edge(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Winner filter: show the conditions, or re-mine them with /edge update."""
    if not await authorize(update, context):
        return
    message = update.effective_message
    args = _raw_args(message).strip().lower()
    import edge

    await asyncio.to_thread(decision_engine.settle_outcomes)
    if args.startswith('update') or args.startswith('refresh'):
        model = await asyncio.to_thread(edge.update)
        found = len(model.get('conditions') or [])
        total = model.get('samples', 0)
        live = model.get('live_samples') or 0
        split = (
            f' ({total - live} stored-signal history + {live} live)'
            if live and total > live
            else ''
        )
        if found:
            note = f'{found} winner condition(s) confirmed on {total} settled alerts{split}.'
        else:
            note = 'No condition confirmed yet - ' + (
                model.get('reason') or 'keep collecting settled alerts'
            )
        await send_text(message, 'Edge model updated\n' + note)
    days = None
    for token in args.split():
        if token.isdigit() and 1 <= int(token) <= 90:
            days = int(token)
            break
    report = await asyncio.to_thread(edge.format_edge_report, days)
    await send_text(message, report)


async def cmd_alertstats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await _alert_stats_flow(update, _raw_args(update.effective_message))


async def cmd_journalsync(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    message = update.effective_message
    raw = _raw_args(message).strip().lower()
    if 'rebuild' in raw:
        report = await asyncio.to_thread(journal.rebuild)
    else:
        report = await asyncio.to_thread(journal.sync)
    await send_text(message, report)


async def cmd_journal(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    message = update.effective_message
    raw = _raw_args(message)
    topic = journal.impact_topic(raw)
    if topic:
        report = await asyncio.to_thread(journal.impact, topic)
        await send_text(message, report)
        return
    text, buttons = await asyncio.to_thread(journal.search_full, raw)
    await send_text(message, text)
    if buttons:
        keyboard = InlineKeyboardMarkup(
            [[InlineKeyboardButton(label, callback_data=data)] for label, data in buttons]
        )
        await message.reply_text('Open a complete day:', reply_markup=keyboard)


async def cmd_impact(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    message = update.effective_message
    report = await asyncio.to_thread(journal.impact, _raw_args(message))
    await send_text(message, report)


async def cmd_ask(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Intelligent natural language Q&A about journal data."""
    if not await authorize(update, context):
        return
    message = update.effective_message
    raw = _raw_args(message)
    if not raw:
        await send_text(message, 'ASK\n' + journal.HELP)
        return
    report = await asyncio.to_thread(journal.answer, raw)
    await send_text(message, report)


async def on_journal(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """jrn:YYYY-MM-DD = full day; jrne:<id> = one entry, every line intact."""
    query = update.callback_query
    if query is None or not query.data:
        return
    await query.answer()
    config = _cfg(context)
    user = query.from_user
    if user is None or user.id not in config.allowed_user_ids:
        await _safe_edit(query, 'Unauthorized.')
        return
    kind, _, arg = query.data.partition(':')
    if kind == 'jrn':
        report = await asyncio.to_thread(journal.day, arg, None, True)
    elif kind == 'jrne':
        report = await asyncio.to_thread(journal.entry_detail, arg)
    else:
        return
    if query.message:
        await send_text(query.message, report)


async def cmd_feel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    message = update.effective_message
    report = await asyncio.to_thread(journal.feel, _raw_args(message))
    await send_text(message, report)


async def cmd_jpat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    report = await asyncio.to_thread(journal.patterns)
    await send_text(update.effective_message, report)


async def cmd_jday(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    message = update.effective_message
    report = await asyncio.to_thread(journal.day, _raw_args(message))
    await send_text(message, report)


async def cmd_jweek(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    report = await asyncio.to_thread(journal.week)
    await send_text(update.effective_message, report)


async def cmd_learn(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    message = update.effective_message
    # /learn <file name> resets and re-reads just that one file; bare /learn
    # stays incremental over the whole folder.
    name = ' '.join(context.args).strip() if context.args else None
    if name:
        await message.reply_text(f'Resetting and re-reading {name} from the Learning folder...')
    else:
        await message.reply_text(
            'Checking the Learning folder against the consolidated learnings - '
            'only missing or changed files are read...'
        )
    try:
        # Incremental: sources already in lessons.json / LEARNINGS.md are kept;
        # only new or edited files are sent to the model.
        report = await asyncio.to_thread(learning.learn, force=False, only=name)
    except actions.ActionError as exc:
        await send_text(message, f'Learning failed: {exc}')
        return
    await send_text(message, learning.format_learn_report(report))


async def cmd_lessons(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await send_text(update.effective_message, learning.format_lessons())


async def cmd_ltrack(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Paper score of every directional LEARNING MATCH (2/3/4pt vs 1.5pt stop)."""
    if not await authorize(update, context):
        return
    await asyncio.to_thread(learning.settle_tracks)
    await send_text(update.effective_message, learning.format_ltrack())


async def cmd_ptrack(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Paper score of every two-above-average candles pair (1.5/2/2.5pt)."""
    if not await authorize(update, context):
        return
    await asyncio.to_thread(momentum.settle_tracks)
    await send_text(update.effective_message, momentum.format_ptrack())


async def cmd_early(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Live state of the early watch, callable while the 2nd candle is forming."""
    if not await authorize(update, context):
        return
    status = await asyncio.to_thread(momentum.early_status)
    await send_text(update.effective_message, momentum.format_early_status(status))


async def _send_chart_photo(message: Message, image: Path, caption: str) -> None:
    try:
        with image.open('rb') as handle:
            await message.reply_photo(photo=handle, caption=caption[:1000])
    except BadRequest:
        with image.open('rb') as handle:
            await message.reply_document(document=handle, caption=caption[:1000])


async def _run_vision(message: Message, run, *args) -> str | None:
    await message.reply_text('Vision check running - up to about a minute...')
    try:
        return await asyncio.to_thread(run, *args)
    except actions.ActionError as exc:
        await message.reply_text(f'Vision unavailable: {exc}')
        return None


async def _alert_vision_flow(update: Update, raw: str) -> None:
    """Judge the newest stored alert against its chart image."""
    message = update.effective_message
    day, window = signal_chart.parse_args(raw)
    row = await asyncio.to_thread(signal_chart.pick_signal, day)
    if row is None:
        await send_text(
            message,
            'No stored TradingBuddy alert to judge yet. Send the chart as a photo '
            'and I will read it on its own.',
        )
        return
    summary = await asyncio.to_thread(signal_chart.summarize, row)
    await send_text(message, 'ALERT UNDER REVIEW\n' + summary)
    image = await asyncio.to_thread(signals.latest_image, day)
    origin = 'TradingBuddy chart'
    if image is None:
        try:
            result = await asyncio.to_thread(_shot_chart, window)
        except actions.ActionError as exc:
            logger.info('no chart for the alert check: %s', exc)
            await send_text(
                message,
                'No chart image is available ('
                + str(exc)
                + '), so the visual check was skipped. The candle outcome is '
                'above; send a chart photo to run the visual check.',
            )
            return
        image = result.document
        origin = 'fresh screenshot'
        if image is None:
            await message.reply_text(result.text)
            return
    await _send_chart_photo(message, image, f'Chart under review ({origin})')
    answer = await _run_vision(message, alert_vision.analyze_alert, image, row)
    if answer:
        await send_text(message, answer)


async def cmd_alertvision(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await _alert_vision_flow(update, _raw_args(update.effective_message))


async def _opportunity_flow(update: Update, window: str) -> None:
    """Snapshot the chart and let vision name the opportunity now."""
    message = update.effective_message
    try:
        result = await asyncio.to_thread(_shot_chart, window)
    except actions.ActionError as exc:
        logger.info('no chart capture, reading candles instead: %s', exc)
        candles = await asyncio.to_thread(decision_engine.chart_decision_suggestion)
        await send_text(
            message,
            'No chart window captured ('
            + str(exc)
            + '), so this comes from the stored 5m candles:\n'
            + candles,
        )
        return
    image = result.document
    if image is None:
        await message.reply_text(result.text)
        return
    await _send_chart_photo(message, image, 'Current chart')
    context_text = await asyncio.to_thread(decision_engine.chart_decision_suggestion)
    answer = await _run_vision(message, alert_vision.analyze_opportunity, image, context_text)
    if answer:
        await send_text(message, answer)
        return
    await send_text(message, 'Indicator-only view:\n' + context_text)


async def cmd_opportunity(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await _opportunity_flow(update, _raw_args(update.effective_message))


async def on_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """A chart photo sent into the chat: read it, against the newest alert."""
    chat = update.effective_chat
    if chat is not None and chat.type in ('group', 'supergroup', 'channel'):
        # An alert group is a silent inbox: keep the image, never post a reply.
        if _signal_reader_will_run():
            return
        message = update.effective_message
        try:
            image = await signals.save_message_photo(message)
        except Exception as exc:
            logger.warning('alert photo save failed: %s', exc)
            return
        caption = (message.caption or '').strip() if message else ''
        if image is not None and caption:
            sender = update.effective_user.id if update.effective_user else 0
            await asyncio.to_thread(signals.record_inbox, chat.id, sender, caption)
        logger.info('saved alert photo from chat %s: %s', chat.id, image)
        return
    if not await authorize(update, context):
        return
    message = update.effective_message
    try:
        image = await signals.save_message_photo(message)
    except Exception as exc:  # download problems are worth reporting, not crashing
        logger.warning('photo download failed: %s', exc)
        await message.reply_text(f'Could not download that photo: {exc}')
        return
    if image is None:
        await message.reply_text('That message has no photo I can read.')
        return
    caption = (message.caption or '').strip()
    day, _window = signal_chart.parse_args(caption)
    plain = bool(re.search(r'\b(no alert|just (the )?chart|chart only)\b', caption, re.I))
    row = None
    if not plain:
        chosen = day or signal_chart.default_day(0)
        row = await asyncio.to_thread(signal_chart.pick_signal, chosen)
    if row is not None:
        summary = await asyncio.to_thread(signal_chart.summarize, row)
        await send_text(message, 'PHOTO CHECK - against the newest stored alert\n' + summary)
    else:
        await send_text(message, 'PHOTO CHECK - reading the chart on its own')
    answer = await _run_vision(message, alert_vision.analyze_photo, image, row)
    if answer:
        await send_text(message, answer)


async def cmd_signalchart(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await _signal_chart_flow(update, _raw_args(update.effective_message))


async def cmd_restart(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await update.effective_message.reply_text('Restarting assistant in 3 seconds...')
    import subprocess
    import sys

    project = Path(__file__).resolve().parent
    bot_script = project / 'bot.py'
    log_path = project / 'bot_run.log'
    restarter_code = (
        'import subprocess, sys, time; '
        'time.sleep(4); '
        'log = open(' + repr(str(log_path)) + ", 'a', encoding='utf-8'); "
        "log.write('\\n--- restarted by /restart ---\\n'); log.flush(); "
        'subprocess.Popen([sys.executable, '
        + repr(str(bot_script))
        + '], cwd='
        + repr(str(project))
        + ', stdout=log, stderr=subprocess.STDOUT, creationflags=0x00000010)'
    )
    subprocess.Popen(
        [sys.executable, '-c', restarter_code],
        cwd=str(project),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW | 0x00000008,
    )
    await asyncio.sleep(1)
    try:
        Path(__file__).with_name('.bot.lock').unlink(missing_ok=True)
    except OSError:
        pass
    os._exit(0)


async def cmd_restartpc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    config = _cfg(context)
    if not config.allow_shell:
        await update.effective_message.reply_text(
            'Shell access is disabled (set ALLOW_SHELL=true to enable it).'
        )
        return

    async def _run() -> ActionResult:
        return await asyncio.to_thread(actions.run_shell, 'shutdown /r /t 5', config.shell_timeout)

    await ask_confirmation(update, context, 'Restart this computer in 5 seconds', _run)


async def cmd_shutdownpc(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    config = _cfg(context)
    if not config.allow_shell:
        await update.effective_message.reply_text(
            'Shell access is disabled (set ALLOW_SHELL=true to enable it).'
        )
        return

    async def _run() -> ActionResult:
        return await asyncio.to_thread(actions.run_shell, 'shutdown /s /t 5', config.shell_timeout)

    await ask_confirmation(update, context, 'Shut down this computer in 5 seconds', _run)


async def cmd_keys(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    config = _cfg(context)
    keys = _raw_args(update.effective_message)
    if not keys:
        await update.effective_message.reply_text(
            'Usage: /keys <keys>\n'
            'Focus a window first: /keys excel :: {ENTER}\n'
            'Examples: /keys {TAB}, /keys {ENTER}, /keys ^s'
        )
        return
    if not config.allow_shell:
        await update.effective_message.reply_text(
            'Shell access is disabled (set ALLOW_SHELL=true to enable it).'
        )
        return

    window = None
    if '::' in keys:
        window, keys = [part.strip() for part in keys.split('::', 1)]
        if not keys:
            await update.effective_message.reply_text('Missing keys after ::')
            return

    async def _run() -> ActionResult:
        if window:
            await asyncio.to_thread(apps.control_window, 'focus', window)
            await asyncio.sleep(0.5)
        return await asyncio.to_thread(actions.send_keys, keys)

    await ask_confirmation(update, context, f'Send keys to the active window: {keys}', _run)


async def cmd_sendtext(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    config = _cfg(context)
    text = _raw_args(update.effective_message)
    if not text:
        await update.effective_message.reply_text(
            'Usage: /sendtext <text>\n'
            'Focus a window first: /sendtext powershell :: a very long string\n'
            'Or by PID: /sendtext 10168 :: a very long string\n'
            'Text is typed directly into the target window.'
        )
        return
    if not config.allow_shell:
        await update.effective_message.reply_text(
            'Shell access is disabled (set ALLOW_SHELL=true to enable it).'
        )
        return

    window = None
    target = 'active window'
    if '::' in text:
        window, text = [part.strip() for part in text.split('::', 1)]
        if not text:
            await update.effective_message.reply_text('Missing text after ::')
            return
        target = window or target

    if window is not None and window.isdigit():
        try:
            info = await asyncio.to_thread(apps.find_window_by_pid, int(window))
            if info is not None:
                target = f'PID {window} ({info.title})'
        except Exception:
            pass

    if window is None:
        try:
            title = await asyncio.to_thread(apps.active_window_title)
            if title:
                target = f'active window ({title})'
        except Exception:
            pass

    async def _run() -> ActionResult:
        if window:
            if window.isdigit():
                info = await asyncio.to_thread(apps.find_window_by_pid, int(window))
                if info is None:
                    raise actions.ActionError(
                        f'No window with PID {window}. Run /apps to get a current PID.'
                    )
                await asyncio.to_thread(apps.control_window, 'focus', info.title)
            else:
                await asyncio.to_thread(apps.control_window, 'focus', window)
            await asyncio.sleep(1.0)
        return await asyncio.to_thread(actions.send_text, text)

    preview = text if len(text) <= 80 else text[:77] + '...'
    await ask_confirmation(
        update, context, f'Send text to {target} ({len(text)} chars): {preview}', _run
    )


# Aliases for the same capability under other names.
cmd_sendlong = cmd_sendtext
cmd_sendlongtext = cmd_sendtext
cmd_longtext = cmd_sendtext
cmd_paste = cmd_sendtext
cmd_type = cmd_sendtext
cmd_box = cmd_sendtext
cmd_sendbox = cmd_sendtext
cmd_sendstring = cmd_sendtext
cmd_longstring = cmd_sendtext


async def cmd_select_all_delete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    config = _cfg(context)
    raw = _raw_args(update.effective_message)
    if not config.allow_shell:
        await update.effective_message.reply_text(
            'Shell access is disabled (set ALLOW_SHELL=true to enable it).'
        )
        return

    window = None
    target = 'active window'
    if '::' in raw:
        window, _ = [part.strip() for part in raw.split('::', 1)]
    elif raw:
        window = raw
    if window:
        target = window
        if window.isdigit():
            try:
                info = await asyncio.to_thread(apps.find_window_by_pid, int(window))
                if info is not None:
                    target = f'PID {window} ({info.title})'
            except Exception:
                pass
    else:
        try:
            title = await asyncio.to_thread(apps.active_window_title)
            if title:
                target = f'active window ({title})'
        except Exception:
            pass

    async def _run() -> ActionResult:
        if window:
            if window.isdigit():
                info = await asyncio.to_thread(apps.find_window_by_pid, int(window))
                if info is None:
                    raise actions.ActionError(
                        f'No window with PID {window}. Run /apps to get a current PID.'
                    )
                await asyncio.to_thread(apps.control_window, 'focus', info.title)
            else:
                await asyncio.to_thread(apps.control_window, 'focus', window)
            await asyncio.sleep(0.5)
        return await asyncio.to_thread(actions.select_all_and_delete)

    await ask_confirmation(update, context, f'Select all and delete in {target}', _run)


# Aliases for the same capability under other names.
cmd_clear = cmd_select_all_delete
cmd_clear_text = cmd_select_all_delete
cmd_clear_input = cmd_select_all_delete
cmd_delete_all = cmd_select_all_delete
cmd_seldelete = cmd_select_all_delete
cmd_select_delete = cmd_select_all_delete
cmd_clear_window = cmd_select_all_delete


# ---------------------------------------------------------------------------
# Mouse control (mouse.py / pyautogui)
# ---------------------------------------------------------------------------

CLICK_BUTTONS = {'left', 'right', 'middle'}
CLICK_DOUBLES = {'double', 'dbl'}
CLICK_USAGE = 'Usage: /click [window ::] [x y] [left|right|middle] [double]'
SCROLL_USAGE = 'Usage: /scroll [up|down|<±n>] [x y]  or  /scroll <window> :: ...'


def _split_window(raw: str) -> tuple[str | None, str]:
    """Split '<window> :: rest' into (window, rest)."""
    if '::' in raw:
        window, rest = [part.strip() for part in raw.split('::', 1)]
        return (window or None), rest
    return None, raw.strip()


def parse_move_args(raw: str) -> tuple[int, int]:
    parts = raw.split()
    if len(parts) != 2:
        raise actions.ActionError('Usage: /move <x> <y> (send /pos first to see coordinates)')
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        raise actions.ActionError(f'Coordinates must be whole numbers: {raw!r}') from None


def parse_nav_args(raw: str) -> tuple[str, int]:
    parts = raw.split()
    if not parts:
        raise actions.ActionError('Usage: /nav <up|down|left|right> [pixels]')
    direction = parts[0].lower()
    if direction not in mouse.NAV_DIRECTIONS:
        raise actions.ActionError('Direction must be up, down, left or right.')
    pixels = mouse.DEFAULT_STEP
    if len(parts) > 1:
        try:
            pixels = int(parts[1])
        except ValueError:
            raise actions.ActionError(f'Bad pixel amount: {parts[1]!r}') from None
    return direction, pixels


def parse_click_args(raw: str) -> tuple[str | None, int | None, int | None, str, bool]:
    """-> (window, x, y, button, double)"""
    window, rest = _split_window(raw)
    button = 'left'
    double = False
    coords: list[int] = []
    for token in rest.split():
        low = token.lower()
        if low in CLICK_BUTTONS:
            button = low
        elif low in CLICK_DOUBLES:
            double = True
        else:
            try:
                coords.append(int(token))
            except ValueError:
                raise actions.ActionError(
                    f'Unknown click argument {token!r}. {CLICK_USAGE}'
                ) from None
    if not coords:
        return window, None, None, button, double
    if len(coords) == 2:
        return window, coords[0], coords[1], button, double
    raise actions.ActionError(
        f'Expected two coordinates (x y), or none for the current position. {CLICK_USAGE}'
    )


def parse_scroll_args(raw: str) -> tuple[str | None, int, int | None, int | None]:
    """-> (window, notches, x, y)"""
    window, rest = _split_window(raw)
    tokens = rest.split()
    notches = mouse.SCROLL_NOTCHES
    idx = 0
    if tokens and tokens[0].lower() in ('up', 'down'):
        positive = tokens[0].lower() == 'up'
        notches = mouse.SCROLL_NOTCHES if positive else -mouse.SCROLL_NOTCHES
        idx = 1
        if len(tokens) > 1:
            try:
                magnitude = abs(int(tokens[1]))
            except ValueError:
                raise actions.ActionError(
                    f'Bad scroll amount: {tokens[1]!r}. {SCROLL_USAGE}'
                ) from None
            notches = magnitude if positive else -magnitude
            idx = 2
    elif tokens:
        try:
            notches = int(tokens[0])
        except ValueError:
            raise actions.ActionError(f'Bad scroll amount: {tokens[0]!r}. {SCROLL_USAGE}')
        idx = 1
    coords: list[int] = []
    for token in tokens[idx:]:
        try:
            coords.append(int(token))
        except ValueError:
            raise actions.ActionError(
                f'Unknown scroll argument {token!r}. {SCROLL_USAGE}'
            ) from None
    if not coords:
        return window, notches, None, None
    if len(coords) == 2:
        return window, notches, coords[0], coords[1]
    raise actions.ActionError(f'Expected 0 or 2 coordinates. {SCROLL_USAGE}')


def parse_drag_args(raw: str) -> tuple[str | None, int, int, int, int]:
    window, rest = _split_window(raw)
    parts = rest.split()
    if len(parts) != 4:
        raise actions.ActionError('Usage: /drag <x1> <y1> <x2> <y2>')
    try:
        x1, y1, x2, y2 = (int(part) for part in parts)
    except ValueError:
        raise actions.ActionError('Drag coordinates must be whole numbers.') from None
    return window, x1, y1, x2, y2


def _focus_window_sync(window: str) -> tuple[int, int]:
    """Focus a window by title/PID and return its (left, top) screen coords."""
    if window.isdigit():
        info = apps.find_window_by_pid(int(window))
        if info is None:
            raise actions.ActionError(
                f'No window with PID {window}. Run /apps to get a current PID.'
            )
        title = info.title
    else:
        title = window
    apps.control_window('focus', title)
    time.sleep(0.4)
    found = apps.get_window(title)
    rect = apps.window_rect(found.hwnd)
    if rect is None:
        raise actions.ActionError(f'Cannot read the position of {found.title!r}.')
    return rect[0], rect[1]


def _resolve_xy_sync(window: str | None, x: int | None, y: int | None) -> tuple[int, int]:
    """Absolute screen coords: window-relative offsets, or current position."""
    if window:
        left, top = _focus_window_sync(window)
        if x is not None and y is not None:
            return left + x, top + y
    if x is None or y is None:
        return mouse.get_position()
    return x, y


def _pos_report() -> ActionResult:
    x, y = mouse.get_position()
    return ActionResult(f'Cursor at ({x}, {y})')


async def cmd_pos(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await _run_and_send_action(update, _pos_report)


async def cmd_move(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    window, rest = _split_window(_raw_args(update.effective_message))
    try:
        x, y = parse_move_args(rest)
    except actions.ActionError as exc:
        await _handle_action_error(update, exc)
        return

    def _run() -> ActionResult:
        gx, gy = _resolve_xy_sync(window, x, y)
        return mouse.move(gx, gy)

    await _run_and_send_action(update, _run)


async def cmd_nav(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    try:
        direction, pixels = parse_nav_args(_raw_args(update.effective_message))
    except actions.ActionError as exc:
        await _handle_action_error(update, exc)
        return
    await _run_and_send_action(update, mouse.nav, direction, pixels)


async def _click_flow(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    raw: str,
    force_button: str | None = None,
    force_double: bool = False,
) -> None:
    try:
        window, x, y, button, double = parse_click_args(raw)
    except actions.ActionError as exc:
        await _handle_action_error(update, exc)
        return
    if force_button:
        button = force_button
    double = double or force_double
    where = f'({x}, {y})' if x is not None else 'current position'
    if window:
        where += f' in window {window!r}'
    label = f'Click {button}{" double" if double else ""} at {where}'

    def _run() -> ActionResult:
        gx, gy = _resolve_xy_sync(window, x, y)
        return mouse.click(gx, gy, button=button, double=double)

    await ask_confirmation(update, context, label, _run)


async def cmd_click(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await _click_flow(update, context, _raw_args(update.effective_message))


async def cmd_rclick(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await _click_flow(update, context, _raw_args(update.effective_message), force_button='right')


async def cmd_dblclick(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await _click_flow(update, context, _raw_args(update.effective_message), force_double=True)


async def cmd_scroll(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    try:
        window, notches, x, y = parse_scroll_args(_raw_args(update.effective_message))
    except actions.ActionError as exc:
        await _handle_action_error(update, exc)
        return

    def _run() -> ActionResult:
        gx, gy = _resolve_xy_sync(window, x, y)
        return mouse.scroll(notches, gx, gy)

    await _run_and_send_action(update, _run)


async def cmd_drag(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    try:
        window, x1, y1, x2, y2 = parse_drag_args(_raw_args(update.effective_message))
    except actions.ActionError as exc:
        await _handle_action_error(update, exc)
        return
    label = f'Drag from ({x1}, {y1}) to ({x2}, {y2})'

    def _run() -> ActionResult:
        if window:
            left, top = _focus_window_sync(window)
            x1g, y1g, x2g, y2g = left + x1, top + y1, left + x2, top + y2
        else:
            x1g, y1g, x2g, y2g = x1, y1, x2, y2
        return mouse.drag(x1g, y1g, x2g, y2g)

    await ask_confirmation(update, context, label, _run)


# ---------------------------------------------------------------------------
# Page navigation — /top /bottom /find plus word navigation ("go to bottom")
# ---------------------------------------------------------------------------


def find_highlight_center(image) -> tuple[int, int] | None:
    """Center of the topmost find/match highlight in a window capture.

    Tries warm colors first (Chromium find bars: yellow/orange), then blue
    text-selection (Notepad/Word/VS Code find), then green/cyan highlights.
    Topmost wins so match #1 in document order is preferred.
    """
    import cv2
    import numpy as np

    rgb = np.asarray(image.convert('RGB'))
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    color_ranges = (
        # yellow / orange — browser find-as-you-type
        ((15, 50, 60), (55, 255, 255)),
        ((5, 80, 80), (25, 255, 255)),
        # blue selection — many desktop editors after Ctrl+F + Enter
        ((95, 40, 40), (130, 255, 255)),
        # green / cyan highlights
        ((40, 40, 50), (90, 255, 255)),
    )
    mask = np.zeros(hsv.shape[:2], dtype=np.uint8)
    for low, high in color_ranges:
        mask = cv2.bitwise_or(mask, cv2.inRange(hsv, low, high))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best: tuple[tuple[int, int], tuple[int, int]] | None = None
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if not (6 <= h <= 100 and w >= 8 and 60 <= w * h <= 60000):
            continue
        key = (y, x)
        center = (x + w // 2, y + h // 2)
        if best is None or key < best[0]:
            best = (key, center)
    return best[1] if best else None


def _point_cursor_to_highlight() -> str:
    """Move the cursor onto the found word; report where it landed."""
    try:
        _, rect = apps.active_window_rect()
        image = apps.capture_rect(rect)
    except actions.ActionError as exc:
        return f'Cursor not moved: {exc}'
    point = find_highlight_center(image)
    if point is None:
        cx = (rect[0] + rect[2]) // 2
        cy = (rect[1] + rect[3]) // 2
        mouse.move(cx, cy)
        return (
            'No match highlight visible - the word may not be on this page '
            '(or this app highlights differently).\n'
            f'Cursor moved to the window center ({cx}, {cy}).'
        )
    gx, gy = rect[0] + point[0], rect[1] + point[1]
    mouse.move(gx, gy)
    return f'Cursor moved to the match at ({gx}, {gy}).'


# ---------------------------------------------------------------------------
# Screen OCR — "go to <text>" finds visible text anywhere and moves the cursor
# ---------------------------------------------------------------------------

_TESSERACT_CANDIDATES = (
    r'C:\Program Files\Tesseract-OCR\tesseract.exe',
    r'C:\Program Files (x86)\Tesseract-OCR\tesseract.exe',
)


def _tesseract_cmd() -> str | None:
    for path in _TESSERACT_CANDIDATES:
        if os.path.isfile(path):
            return path
    import shutil

    return shutil.which('tesseract')


def _ocr_query_matches(image, query: str) -> list[tuple[int, int]]:
    """Centers (image-local) of every OCR match for query on image."""
    import pytesseract

    cmd = _tesseract_cmd()
    if not cmd:
        return []
    pytesseract.pytesseract.tesseract_cmd = cmd
    data = pytesseract.image_to_data(image, config='--psm 11', output_type=pytesseract.Output.DICT)
    words: list[dict] = []
    for i, raw in enumerate(data['text']):
        token = (raw or '').strip()
        if not token:
            continue
        try:
            conf = int(float(data['conf'][i]))
        except (TypeError, ValueError):
            continue
        if conf < 40:
            continue
        words.append(
            {
                'text': token,
                'left': int(data['left'][i]),
                'top': int(data['top'][i]),
                'width': int(data['width'][i]),
                'height': int(data['height'][i]),
                'block': int(data['block_num'][i]),
                'par': int(data['par_num'][i]),
                'line': int(data['line_num'][i]),
            }
        )
    query = ' '.join(query.lower().split())
    if not query or not words:
        return []
    lines: dict[tuple, list[dict]] = {}
    for word in words:
        lines.setdefault((word['block'], word['par'], word['line']), []).append(word)
    matches: list[tuple[int, int]] = []
    for line_words in lines.values():
        line_words.sort(key=lambda w: w['left'])
        joined_parts: list[str] = []
        spans: list[tuple[int, int, dict]] = []
        cursor = 0
        for index, word in enumerate(line_words):
            if index:
                joined_parts.append(' ')
                cursor += 1
            start = cursor
            joined_parts.append(word['text'])
            cursor += len(word['text'])
            spans.append((start, cursor, word))
        joined = ''.join(joined_parts).lower()
        compact_query = query.replace(' ', '')
        compact_joined = joined.replace(' ', '')
        found_spans: list[dict] = []
        pos = joined.find(query)
        if pos >= 0:
            end = pos + len(query)
            found_spans = [w for s, e, w in spans if e > pos and s < end]
        elif compact_query and compact_query in compact_joined:
            # OCR glued words together — take the whole line as a rough hit.
            found_spans = [w for _, _, w in spans]
        if not found_spans:
            continue
        left = min(w['left'] for w in found_spans)
        top = min(w['top'] for w in found_spans)
        right = max(w['left'] + w['width'] for w in found_spans)
        bottom = max(w['top'] + w['height'] for w in found_spans)
        matches.append(((left + right) // 2, (top + bottom) // 2))
    return matches


def _telegram_screen_rects() -> list[tuple[int, int, int, int]]:
    rects: list[tuple[int, int, int, int]] = []
    for window in apps.list_windows():
        label = f'{window.process} {window.title}'.lower()
        if 'telegram' not in label:
            continue
        rect = apps.window_rect(window.hwnd)
        if rect:
            rects.append(rect)
    return rects


def _point_in_rects(rects: list[tuple[int, int, int, int]], x: int, y: int) -> bool:
    return any(left <= x < right and top <= y < bottom for left, top, right, bottom in rects)


def find_text_on_screen(query: str) -> str:
    """OCR the whole screen, move the cursor to query, return a status line.

    Matches inside Telegram windows are ignored so the message you just sent
    is never treated as the target. Prefers the match under the focused
    window when several are visible. Returns "" when the text is not on screen.
    """
    from PIL import ImageGrab

    query = query.strip()
    if not query:
        raise actions.ActionError('Nothing to find - give some text to search for.')
    if _tesseract_cmd() is None:
        raise actions.ActionError("Tesseract OCR is not installed (needed for 'go to <text>').")
    apps.virtual_origin()  # DPI-aware before capture
    image = ImageGrab.grab(all_screens=True)
    local_matches = _ocr_query_matches(image, query)
    if not local_matches:
        return ''
    origin_x, origin_y = apps.virtual_origin()
    screen_matches = [(origin_x + x, origin_y + y) for x, y in local_matches]
    skip = _telegram_screen_rects()
    screen_matches = [(x, y) for x, y in screen_matches if not _point_in_rects(skip, x, y)]
    if not screen_matches:
        return ''
    active_rect: tuple[int, int, int, int] | None = None
    try:
        _, active_rect = apps.active_window_rect()
    except actions.ActionError:
        active_rect = None
    chosen = screen_matches[0]
    if active_rect is not None:
        for point in screen_matches:
            if _point_in_rects([active_rect], point[0], point[1]):
                chosen = point
                break
    mouse.move(chosen[0], chosen[1])
    return f'Found {query!r} on screen - cursor moved to ({chosen[0]}, {chosen[1]}).'


async def _run_page_nav(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    page_nav: tuple[str, str | None],
) -> None:
    config = _cfg(context)
    if not config.allow_shell:
        await update.effective_message.reply_text(
            'Shell access is disabled (set ALLOW_SHELL=true to enable it).'
        )
        return
    action, query = page_nav
    if action == 'find':
        query = query or ''
        # Primary: OCR the visible screen and park the cursor on the text.
        try:
            note = await asyncio.to_thread(find_text_on_screen, query)
        except actions.ActionError as exc:
            await _handle_action_error(update, exc)
            return
        if note:
            await send_result(update.effective_message, actions.ActionResult(note))
            return
        # Fallback: text is not on screen — use the app's own find (Ctrl+F).
        try:
            found = await asyncio.to_thread(actions.find_on_page, query)
        except actions.ActionError as exc:
            await _handle_action_error(update, exc)
            return
        await asyncio.sleep(0.6)  # let the highlight render
        note = await asyncio.to_thread(_point_cursor_to_highlight)
        if 'No match highlight' in note or 'Cursor not moved' in note:
            # Non-browser apps (Notepad, Word, Explorer…) often need Enter
            # to jump to the first match after Ctrl+F + typing.
            try:
                await asyncio.to_thread(actions.send_keys, 'enter')
                await asyncio.sleep(0.5)
                retry = await asyncio.to_thread(_point_cursor_to_highlight)
                if 'Cursor moved to the match' in retry:
                    note = retry + '\n(pressed Enter to jump to the match)'
            except actions.ActionError:
                pass
        await send_result(
            update.effective_message,
            actions.ActionResult(
                f'{query!r} is not visible on screen.\n' + found.text + '\n' + note
            ),
        )
    elif action == 'move':
        raw = query or ''
        try:
            xs, ys = raw.split(',', 1)
            x, y = int(float(xs.strip())), int(float(ys.strip()))
        except (ValueError, AttributeError):
            await update.effective_message.reply_text(
                f'Bad coordinates: {raw!r}\n'
                'Usage: go to <x> <y>   or   go to <x>,<y>   or   /move <x> <y>\n'
                'Send /pos first to see where the cursor is.'
            )
            return
        await _run_and_send_action(update, mouse.move, x, y)
    elif action == 'top':
        await _run_and_send_action(update, actions.page_top)
    else:
        await _run_and_send_action(update, actions.page_bottom)


async def cmd_top(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await _run_page_nav(update, context, ('top', None))


async def cmd_bottom(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    await _run_page_nav(update, context, ('bottom', None))


async def cmd_find(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    text = _raw_args(update.effective_message)
    if not text:
        await update.effective_message.reply_text(
            'Usage: /find <text>\nExample: /find support level'
        )
        return
    await _run_page_nav(update, context, ('find', text))


# ---------------------------------------------------------------------------
# /remote — inline button panel with a live desktop view
# ---------------------------------------------------------------------------

REMOTE_CAPTION = '🖥️ PC Remote — red ring marks the cursor; this view refreshes after each action'


def remote_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton('⬅️', callback_data='m:nav:left'),
                InlineKeyboardButton('⬆️', callback_data='m:nav:up'),
                InlineKeyboardButton('⬇️', callback_data='m:nav:down'),
                InlineKeyboardButton('➡️', callback_data='m:nav:right'),
            ],
            [
                InlineKeyboardButton('🖱 L', callback_data='m:click:left'),
                InlineKeyboardButton('🖱 R', callback_data='m:click:right'),
                InlineKeyboardButton('🖱 2x', callback_data='m:click:double'),
                InlineKeyboardButton('📍 Pos', callback_data='m:pos'),
            ],
            [
                InlineKeyboardButton('▲ Scroll', callback_data='m:scroll:up'),
                InlineKeyboardButton('▼ Scroll', callback_data='m:scroll:down'),
                InlineKeyboardButton('⏪ Copy', callback_data='m:key:ctrl+c'),
                InlineKeyboardButton('📋 Paste', callback_data='m:key:ctrl+v'),
            ],
            [
                InlineKeyboardButton('F5', callback_data='m:key:f5'),
                InlineKeyboardButton('Alt+F4', callback_data='m:key:alt+f4'),
                InlineKeyboardButton('↵ Enter', callback_data='m:key:enter'),
                InlineKeyboardButton('⇥ Tab', callback_data='m:key:tab'),
            ],
            [
                InlineKeyboardButton('Esc', callback_data='m:key:esc'),
                InlineKeyboardButton('⌫ Bksp', callback_data='m:key:backspace'),
                InlineKeyboardButton('📸 Refresh', callback_data='m:refresh'),
            ],
            [
                InlineKeyboardButton('←', callback_data='m:key:left'),
                InlineKeyboardButton('↑', callback_data='m:key:up'),
                InlineKeyboardButton('↓', callback_data='m:key:down'),
                InlineKeyboardButton('→', callback_data='m:key:right'),
            ],
        ]
    )


def _capture_remote_view() -> io.BytesIO:
    """Whole desktop as an in-memory JPEG with the cursor ring marked."""
    from PIL import ImageDraw, ImageGrab

    apps._bind()  # DPI awareness, so cursor and capture use the same coords
    image = ImageGrab.grab(all_screens=True)
    full_width, full_height = image.size
    marker: tuple[int, int, int, int] | None = None
    try:
        cursor_x, cursor_y = mouse.get_position()
        origin_x, origin_y = apps.virtual_origin()
        px, py = cursor_x - origin_x, cursor_y - origin_y
        if 0 <= px < full_width and 0 <= py < full_height:
            marker = (px, py, cursor_x, cursor_y)
    except actions.ActionError:
        marker = None  # marker is best-effort; still send the plain capture
    image.thumbnail((1024, 768))
    if marker is not None:
        # Draw after scaling so the ring stays crisp on any display size.
        px, py, cursor_x, cursor_y = marker
        scale = image.size[0] / full_width
        mx, my = px * scale, py * scale
        draw = ImageDraw.Draw(image)
        radius = 12
        red = (255, 40, 40)
        draw.ellipse(
            (mx - radius, my - radius, mx + radius, my + radius),
            outline=red,
            width=3,
        )
        draw.line((mx - radius * 2, my, mx + radius * 2, my), fill=red, width=2)
        draw.line((mx, my - radius * 2, mx, my + radius * 2), fill=red, width=2)
        label = f'{cursor_x},{cursor_y}'
        box = (
            mx + radius + 6,
            my + radius + 4,
            mx + radius + 14 + 6 * len(label),
            my + radius + 20,
        )
        draw.rectangle(box, fill=(0, 0, 0))
        draw.text((box[0] + 4, box[1] + 2), label, fill=(255, 255, 255))
    buffer = io.BytesIO()
    buffer.name = 'remote.jpg'
    image.save(buffer, 'JPEG', quality=70)
    buffer.seek(0)
    return buffer


def _remote_action(data: str) -> str:
    """Run one panel action synchronously; returns short result text."""
    parts = data.split(':')
    kind = parts[0]
    if kind == 'nav' and len(parts) == 2:
        return mouse.nav(parts[1]).text
    if kind == 'click' and len(parts) == 2:
        if parts[1] == 'double':
            return mouse.click(double=True).text
        if parts[1] in CLICK_BUTTONS:
            return mouse.click(button=parts[1]).text
    if kind == 'scroll' and len(parts) == 2 and parts[1] in ('up', 'down'):
        amount = mouse.SCROLL_NOTCHES
        if parts[1] == 'down':
            amount = -amount
        return mouse.scroll(amount).text
    if kind == 'key' and len(parts) >= 2:
        return actions.send_keys(':'.join(parts[1:])).text
    if kind == 'pos':
        x, y = mouse.get_position()
        return f'Cursor at ({x}, {y})'
    if kind == 'refresh':
        return 'View refreshed'
    raise actions.ActionError(f'Unknown remote action: {data!r}')


async def _refresh_remote_view(context: ContextTypes.DEFAULT_TYPE, caption: str) -> None:
    state = context.chat_data.get('remote')
    if not state:
        return
    try:
        photo = await asyncio.to_thread(_capture_remote_view)
        await context.bot.edit_message_media(
            chat_id=state['chat_id'],
            message_id=state['message_id'],
            media=InputMediaPhoto(media=photo, caption=caption[:1024]),
            reply_markup=remote_keyboard(),
        )
    except BadRequest as exc:
        if 'not modified' not in str(exc).lower():
            logger.debug('remote view edit failed: %s', exc)
    except TelegramError as exc:
        logger.debug('remote view refresh failed: %s', exc)


async def cmd_remote(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    chat = update.effective_chat
    photo = await asyncio.to_thread(_capture_remote_view)
    message = await update.effective_message.reply_photo(
        photo=photo, caption=REMOTE_CAPTION, reply_markup=remote_keyboard()
    )
    context.chat_data['remote'] = {
        'chat_id': chat.id if chat else 0,
        'message_id': message.message_id,
    }


async def on_remote(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    if not await authorize(update, context):
        await query.answer()
        return
    data = (query.data or '')[2:]  # strip the "m:" prefix
    lock = context.chat_data.setdefault('remote_lock', asyncio.Lock())
    async with lock:
        try:
            result_text = await asyncio.to_thread(_remote_action, data)
        except actions.ActionError as exc:
            await query.answer(text=f'Error: {exc}'[:200])
            return
        except Exception:
            logger.exception('remote action failed: %s', data)
            await query.answer(text='Action failed - check the bot console.')
            return
        await query.answer(text=result_text[:200])
        if data == 'pos':
            return  # position toast is enough, skip the screen refresh
        await asyncio.sleep(0.35)  # let the screen settle before capturing
        await _refresh_remote_view(context, f'✅ {result_text}'[:1024])


# ---------------------------------------------------------------------------
# Typing mode — plain chat messages go into the active window (/typeon)
# ---------------------------------------------------------------------------


async def cmd_typeon(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    config = _cfg(context)
    if not config.allow_shell:
        await update.effective_message.reply_text(
            'Typing mode needs shell access (set ALLOW_SHELL=true).'
        )
        return
    context.chat_data['typing_mode'] = True
    await update.effective_message.reply_text(
        '⌨️ Typing mode ON.\n'
        'Plain messages you send are now typed into the active window.\n'
        'Commands (/...) still work normally. Send /typeoff to stop.'
    )


async def cmd_typeoff(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await authorize(update, context):
        return
    context.chat_data['typing_mode'] = False
    await update.effective_message.reply_text(
        '⌨️ Typing mode OFF. Normal assistant routing restored.'
    )


async def _type_into_active(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    config = _cfg(context)
    if not config.allow_shell:
        await update.effective_message.reply_text(
            'Shell access is disabled (set ALLOW_SHELL=true to enable typing).'
        )
        return
    try:
        await asyncio.to_thread(actions.send_text, text)
    except actions.ActionError as exc:
        await _handle_action_error(update, exc)
        return
    if context.chat_data.get('remote'):
        await asyncio.sleep(0.35)
        await _refresh_remote_view(context, f'⌨️ Typed: {text}'[:1024])


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    error = context.error
    # BadRequest subclasses NetworkError, but it means a bad API call (edited
    # message gone, unmodified photo), which is worth reporting - only real
    # transport failures are quiet.
    if isinstance(error, NetworkError) and not isinstance(error, BadRequest):
        logger.warning('Telegram network error (retrying): %s', error)
        return
    logger.error('Unhandled error', exc_info=error)
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text(
                'Something went wrong. Check the bot console.'
            )
        except Exception:
            logger.debug('could not report error to user', exc_info=True)
