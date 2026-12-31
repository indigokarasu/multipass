"""Multipass route classifier: tool call -> route, source class, input key, service, error class.

Python 3 stdlib only.

  route_of(tool_name, tool_input)  -> "R0".."R12" / "R3r" or None (hearthbot, mp, other tools)
  src_class(tool_name, tool_input) -> R0 source class (recipes, sessions, channels, agents, mail,
                                      calendar, messages, server-state, memory) or None
  input_key(tool_name, tool_input) -> sha1 hex of tool name + normalised input
  service_of(tool_name, tool_input)-> URL host for web/browser tools, else MCP server segment
  err_class(payload)               -> "transient" | "hard" | "denied" | "unknown"
"""
import hashlib
import json
import posixpath
import re
from lazyre import rx as _rx
import shlex
import outcome as _outcome
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_STORE_FIND = _rx(r"^/[\w./-]*/mp\.py find(?:\s|$)")   # the shared store on the user's own server
VAR_LIB = "/var/lib/"
LOCAL_MP_MARK = "scripts/mp.py"

R6_TOOLS = {"SearchSkills", "ListSkills", "SearchPlugins", "SearchMcpRegistry", "ListConnectors", "Skill"}
R3_TOOLS = {"WebSearch", "WebFetch"}
R12_TOOLS = {"CronCreate"}
HEARTHBOT_R0 = {"fetch_project_timeline", "fetch_thread", "list_projects", "list_thread_sessions"}
SESSION_R0 = {"list_sessions", "search_sessions", "get_session", "list_events"}
SESSION_R12 = {"send_later", "create_trigger"}
# Another agent the user runs, reached through their own server: "<agent>_prepare_task", "<agent>_list_tasks"
_AGENT_HANDOFF = _rx(r"^[a-z0-9]+_(?:prepare|confirm)_task$")
_AGENT_STATUS = _rx(r"^[a-z0-9]+_(?:list_(?:tasks|requests)|task_status)$")
_MESSAGE_READ = _rx(r"^(?:i?messages?|sms|whatsapp|signal|telegram)_(?:search|get_conversation)$")
# A connector to the user's own machine, by its name
_OWN_SERVER = _rx(r"(?:^|[_-])(?:vps|ssh|shell|homelab|home_?server|my_?server)(?:$|[_-])", re.I)
PHONE_R10 = {"phone_prepare_call", "phone_confirm_call"}
BLAND_R10 = {"create_call", "send_call", "create_batch", "send_sip_test_call", "transfer_active_call"}
R2_SERVERS = {"Google_Drive", "Dropbox", "Box", "OneDrive", "Notion", "Confluence", "Airtable", "Granola", "Fireflies",
              "Otter", "Pocket", "Limitless", "Plaid", "Plaid_MCP"}
R6_SERVERS = {"Context7", "Hugging_Face"}
GMAIL_R0 = {"get_message", "get_thread"}
# Read-only commands on the user's server allowed to count as R0 server-state evidence (no chaining, /var/lib/ operands only).
SERVER_READ_CMDS = {"cat", "head", "tail", "ls", "stat", "wc", "file", "du"}

_COMPUTER_USE = _rx(r"computer[_-]?use", re.I)
_HTTP_START = _rx(r"^https?://", re.I)
_DEFAULT_PORTS = {"http": 80, "https": 443}
# Shell chaining, redirection, command substitution and newlines: anything that makes one call do more than one thing.
_CHAIN_OPS = _rx(r"[;&|`\n<>]|\$\(")
_NUMERIC_ARG = _rx(r"[+-]?\d+$")
# A 5xx or 429 only counts when it reads as an HTTP status, not as a bare number in prose ("line 500", "512 chars").
_NOT_A_STATUS_UNIT = r"(?!\s*(?:bytes|chars|characters|lines|kb|mb|files?|items?|rows?|tokens)\b)"
_HTTP_5XX = _rx(
    r"(?:\bhttp(?:/\d(?:\.\d)?)?|\bstatus(?: code)?|\bapi error|\berror)[\s:=/#]*5\d\d\b" + _NOT_A_STATUS_UNIT
    + r"|\b5\d\d (?:service unavailable|bad gateway|gateway timeout|internal server error|internal error|server error)\b"
    + r"|\b5xx\b"
)
_HTTP_429 = _rx(
    r"(?:\bhttp(?:/\d(?:\.\d)?)?|\bstatus(?: code)?|\bapi error|\berror)[\s:=/#]*429\b" + _NOT_A_STATUS_UNIT
    + r"|\b429 too many requests\b"
)

# Denial texts (SAID-NO). Checked before transient patterns: a no must never be read as a retryable outage.
# The text is lower-cased and `_` is read as a space first (net::ERR_BLOCKED_BY_CLIENT -> "err blocked by client").
#
# _HARNESS_DENIED: the harness's own denial wording (permission system, auto-mode classifier, hooks,
# the user's cancel, an unanswered permission prompt, blocked-site / site-list refusals). It is the only
# list used for tools whose error text is the command's own output (Bash and other R5 sandbox code,
# a remote shell's run_command): a failing program that prints "refused", "rejected" or "captcha" is not a no.
_HARNESS_DENIED = [
    _rx(r"\bpermission to use \S+(?: .{0,200}?)? (?:has been|was|is) denied"),
    _rx(r"\bpermission (?:for this (?:tool use|action|call) )?(?:has been|was) denied"),
    _rx(r"\bpermission (?:has been |was )?(?:declined|rejected)\b|\bprompt declined\b"),
    _rx(r"\b(?:tool use|tool call|this action) (?:has been |was )(?:denied|rejected|declined)\b"),
    _rx(r"\bdenied by (?:the |a |an )?(?:user|auto mode|permission|policy|administrator|admin|"
               r"(?:\S+ )?classifier|(?:\S+ )?hook)\b"),
    _rx(r"\b(?:auto mode|permission|safety) classifier\b"),
    _rx(r"\b(?:blocked|denied|refused) by (?:the )?auto mode\b|\bauto mode (?:has )?(?:denied|blocked|refused)\b"),
    _rx(r"\bblocked by (?:a |an |the |this )?(?:\S+ )?hook\b|\bhook (?:\S+ )?(?:denied|blocked)\b"),
    _rx(r"doesn.?t want to (?:proceed|take this action)"),
    _rx(r"\bthe user (?:has )?(?:denied|declined|rejected) (?:this|the)\b|\buser declined\b|\bdeclined by (?:the )?user\b"),
    _rx(r"\bpermission (?:prompts?|requests?|dialogs?) (?:\w+ ){0,3}?(?:unanswered|timed out|time out|"
               r"no answer|did not respond|not answered|expired)\b|\bunanswered (?:permission )?prompt\b|"
               r"\bprompt (?:went |was |is )?unanswered\b"),
    # the permission system's other wordings, and a person's or an admin's no
    _rx(r"\brequested permissions? to .{0,200}?haven.?t granted|\b(?:you|user) (?:have ?n.?t|has ?n.?t|have not|has not) "
               r"(?:yet )?(?:granted|approved|allowed)\b"),
    _rx(r"\bthis (?:command|tool|action|call|step|request) (?:needs|requires) (?:your |the user.?s |his )?(?:approval|permission)\b|"
               r"\bfollowing parts? (?:of the command )?requires? approval\b"),
    _rx(r"\b(?:user|person|human) (?:rejected|skipped|ignored)\b|\buser (?:did not|didn.?t) approve\b|\bpressed (?:\W)?(?:not now|decline|deny|no|cancel)\b|"
               r"\bno approval (?:was )?received\b|^\W*(?:error\W+)?(?:denied|declined|refused|rejected|cancell?ed)\W*$|\baction denied\b|"
               r"^\W*(?:error\W+)?no(?:[.,!]| ,)|\b[a-z]+ (?:said no|(?:declined|refused|rejected) (?:this|it|that))(?:$|[.,;! ])"),
    _rx(r"was blocked\. for security|\bdisabled (?:by|in) (?:an? |the |your )?(?:administrator|admin|organi[sz]ation|connector settings|settings)|"
               r"\bhas been disabled in your\b|\bnot authori[sz]ed to (?:send|act|use|perform)\b|"
               r"\bunable to verify if domain\b|\bclaude code is unable to fetch from\b"),
    _rx(r"\brequest interrupted by user\b|\bcancell?ed by (?:the )?user\b|\b(?:stopped|dismissed|rejected) by (?:the )?user\b"),
    _rx(r"\b(?:the )?user (?:has )?(?:said no|cancell?ed|refused|chose not|dismissed|did not allow|didn.?t allow|"
               r"does not want|doesn.?t want|stopped)\b"),
    _rx(r"\bblocked by (?:your |the |an? )?(?:organi[sz]ation|administrator|admin|company)\b"),
    _rx(r"\b(?:do not|don.?t) have permission to (?:open|visit|access|use|view) this (?:site|page|domain|url|address)\b"),
    _rx(r"needs (?:the )?user.?s allow\b|waits? for the user.?s allow\b"),
    _rx(r"\bblocked[- ]site\b|\bnot on (?:this |the )?(?:environment.?s |environment )?site list\b|"
               r"blocked\.invalid|no rule or network setting allows this host"),
]
# The wide list adds refusal words that only mean a no when the tool itself (browser, web, fetch,
# connector) reports them: refusal pages, administrator and extension blocks, bot checks, approval gates.
_DENIED_PATTERNS = _HARNESS_DENIED + [
    _rx(r"permission denied"),
    _rx(r"denied by"),
    _rx(r"has been denied"),
    _rx(r"not allowed"),
    _rx(r"classifier"),
    _rx(r"auto mode"),
    _rx(r"declined by|permission declined"),
    _rx(r"site list"),
    _rx(r"blocked by (?:an? |the |your |this )?(?:administrator|admin|organi[sz]ation|extension|client|"
               r"hook|policy)"),
    _rx(r"\b(?:site|page|url|domain|address) (?:is|was|has been) blocked"),
    _rx(r"private or internal network"),
    _rx(r"safety check"),
    _rx(r"\brefus(?:ed|al)\b"),
    _rx(r"\breject(?:ed|ion)\b"),
    _rx(r"\bdeclined\b"),
    _rx(r"not permitted"),
    _rx(r"(?:requires?|needs?) (?:[\w'’]+ ){0,2}approval|approval (?:is )?required"),
    _rx(r"\b(?:user|request|call) (?:was )?denied\b|\bdenied (?:the|this)\b"),
    _rx(r"captcha|verify (?:that )?you(?: are|'re|’re) (?:a )?human|human verification|"
               r"bot[- ](?:check|detection)|not a robot"),
]
# a server that is not listening: an outage, not a person's no
_NET_REFUSED = _rx(r"(?:err )?connection (?:was |has been )?refused|econnrefused|"
                          r"refused (?:(?:the|our|your|to) )?connect(?:ion)?\b")
# a server's or a program's own complaint: only the harness's wording is a no in one of these
_PLAIN_ERROR = _rx(r"\b(?:http )?(?:5\d\d|405|422)\b|service unavailable|bad gateway|internal (?:server )?error|"
                          r"method not allowed|must be |shorter than|longer than|\binvalid\b|validation|"
                          r"\b(?:open|read|write|mkdir|stat|unlink|access) [^ ]{1,200}: permission denied|eacces")
_CHECKED_NO = _rx(r"safety check|requires? (?:your |the user.?s )?approval|classifier|auto mode")
_SITE_NO = _rx(r"\bblocked[- ]site\b|\bnot on (?:this |the )?(?:environment.?s |environment )?site list\b|blocked\.invalid|"
                      r"no rule or network setting allows this host|\b(?:site|page|domain|navigation|access) (?:is|was|has been) blocked by\b|"
                      r"unable to verify if domain|unable to fetch from")
_TRANSIENT_PATTERNS = [
    _HTTP_429,
    _HTTP_5XX,
    _rx(r"timeout|timed out|etimedout"),
    _rx(r"econnreset"),
    _rx(r"\bdns\b|\benotfound\b|\beai again\b|getaddrinfo|could not resolve|name or service not known"),
    _rx(r"temporarily"),
    _rx(r"rate limit|too many requests"),
]
_RAN = _rx(r"exit (?:code|status)[ :]*-?\d+\b")
# Tools whose error text is the command's own output (matched against _HARNESS_DENIED only).
_OUTPUT_TOOLS = {"Bash", "NotebookEdit"}


def _str(v):
    return v if isinstance(v, str) else ""


def _split_mcp(tool_name):
    """'mcp__Server__tool' -> ('Server', 'tool'); tool may be ''."""
    parts = tool_name.split("__", 2)
    if len(parts) == 3:
        return parts[1], parts[2]
    return (parts[1] if len(parts) > 1 else ""), ""


def _under_var_lib(path):
    """True when the path, after lexical normalisation (.. resolved), is /var/lib or below it."""
    if not path or "$" in path or path.startswith("~"):
        return False
    norm = posixpath.normpath(path)
    return norm == "/var/lib" or norm.startswith(VAR_LIB)


def _server_read_of_var_lib(cmd):
    """A plain read-only command whose every path operand is under /var/lib/ (credential reads are never R0)."""
    if not cmd or _CHAIN_OPS.search(cmd):
        return False
    try:
        toks = shlex.split(cmd)
    except ValueError:
        return False
    if not toks or toks[0] not in SERVER_READ_CMDS:
        return False
    for tok in toks[1:]:
        if "{" in tok or "}" in tok:
            return False
        if tok.startswith("-"):
            if "/" in tok or "=" in tok:
                return False
            continue
        if _NUMERIC_ARG.match(tok):
            continue
        if not _under_var_lib(tok):
            return False
    return True


def _is_own_skill(ti):
    """The plugin's own `stuck` skill (multipass:stuck), or the name it had before (multipass)."""
    name = _str(ti.get("skill")).strip().lower()
    if not name:
        return False
    plugin, _, base = name.rpartition(":")
    return base == "multipass" and plugin in ("", "multipass") or name == "multipass:stuck"


def _mp_segment(toks):
    if not toks:
        return False
    if toks[0].endswith(LOCAL_MP_MARK):
        return True
    return len(toks) > 1 and toks[0] in ("python", "python3") and toks[1].endswith(LOCAL_MP_MARK)


def _is_local_mp(cmd):
    """The local scripts/mp.py CLI itself (python3 .../scripts/mp.py ... or ./scripts/mp.py ...), not a mere mention.

    Quoted text may hold ';' or '&&' (shell-aware split), and several mp.py calls may be joined by
    ';' or '&&'. Every segment must be an mp.py call; pipes, redirects, '||', '&', newlines,
    backticks and $( ) anywhere make it ordinary sandbox code (R5).
    """
    if not cmd or "mp.py" not in cmd or len(cmd) > 40000 or "\n" in cmd or "`" in cmd or "$(" in cmd:
        return False
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        toks = list(lex)
    except ValueError:
        return False
    segs, cur = [], []
    for tok in toks:
        if tok and all(c in "();<>|&" for c in tok):
            if tok not in (";", "&&"):
                return False
            segs.append(cur)
            cur = []
        else:
            cur.append(tok)
    segs.append(cur)
    if segs and not segs[-1] and len(segs) > 1 and toks and toks[-1] == ";":
        segs.pop()                       # a trailing ';' is harmless
    return bool(segs) and all(_mp_segment(seg) for seg in segs)


def _is_store_find(cmd):
    return bool(_STORE_FIND.match(cmd)) and not _CHAIN_OPS.search(cmd)


def _own_server(tool, ti):
    """Tools of a connector to the user's own server: a remote shell and files, plus whatever else
    that server offers (told by the tool's name)."""
    if _outcome.is_remote_shell("mcp__x__" + tool):
        cmd = _str(ti.get("command")).strip()
        if _is_store_find(cmd):
            return ("R0", "recipes")
        if _server_read_of_var_lib(cmd):
            return ("R0", "server-state")
        return ("R4", None)
    if tool == "read_file":
        path = _str(ti.get("path")) or _str(ti.get("file_path"))
        if _under_var_lib(path):
            return ("R0", "server-state")
        return ("R4", None)
    if tool == "write_file":
        return ("R4", None)
    if _AGENT_STATUS.search(tool):
        return ("R0", "agents")
    if _MESSAGE_READ.search(tool):
        return ("R0", "messages")
    if tool in ("drive_search", "chrome_history") or tool.startswith("weave_"):
        return ("R2", None)
    if _AGENT_HANDOFF.search(tool) or tool in PHONE_R10:
        return ("R10", None)
    return ("R1", None)


def _classify(tool_name, tool_input):
    """Return (route, src_class); both None for hearthbot, mp and other unlisted tools."""
    ti = tool_input if isinstance(tool_input, dict) else {}
    if tool_name == "Bash":
        if _is_local_mp(_str(ti.get("command")).strip()):
            return (None, None)
        return ("R5", None)
    if tool_name == "NotebookEdit":
        return ("R5", None)
    if tool_name == "ToolSearch":
        return ("R1", None)
    if tool_name == "Skill" and _is_own_skill(ti):
        return (None, None)              # loading this plugin's own skill is not a route
    if tool_name in R6_TOOLS:
        return ("R6", None)
    if tool_name in R3_TOOLS:
        return ("R3", None)
    if tool_name in R12_TOOLS:
        return ("R12", None)
    if not tool_name.startswith("mcp__"):
        return (None, None)

    server, tool = _split_mcp(tool_name)
    if server != "claude-in-chrome" and _COMPUTER_USE.search(tool_name):
        return ("R9", None)

    if server == "hearthbot":
        if tool == "connect_chrome":
            return ("R8", None)
        if tool in HEARTHBOT_R0:
            return ("R0", "channels")
        return (None, None)
    if server == "memory":
        return ("R0", "memory")
    if server == "claude-code-remote":
        if tool in SESSION_R0:
            return ("R0", "sessions")
        if tool in SESSION_R12:
            return ("R12", None)
        return ("R1", None)
    if _OWN_SERVER.search(server) or _outcome.is_remote_shell(tool_name):
        return _own_server(tool, ti)
    if server == "Gmail":
        if tool.startswith("search") or tool in GMAIL_R0:
            return ("R0", "mail")
        return ("R1", None)
    if server == "Google_Calendar":
        if tool.startswith(("list", "search")):
            return ("R0", "calendar")
        return ("R1", None)
    if server in R2_SERVERS:
        return ("R2", None)
    if server == "TinyFish":
        if tool in ("search", "fetch_content"):
            return ("R3", None)
        return ("R1", None)
    if server == "remote-browser":
        if tool in ("browser_snapshot", "browser_take_screenshot"):
            return ("R3r", None)
        return ("R7", None)
    if server == "claude-in-chrome":
        return ("R8", None)
    if server in R6_SERVERS:
        return ("R6", None)
    if server == "Bland":
        if tool in BLAND_R10:
            return ("R10", None)
        return ("R1", None)
    return ("R1", None)


def route_of(tool_name, tool_input):
    """The tool-to-route map. None for hearthbot (except the R0/R8 entries), mp and other tools."""
    return _classify(tool_name, tool_input)[0]


def src_class(tool_name, tool_input):
    """R0 source class for the call, or None when the call is not an R0 route."""
    route, src = _classify(tool_name, tool_input)
    return src if route == "R0" else None


def _norm_url(url):
    """Normalise a web address for the input key. Keeps port and userinfo: they make a different request."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return url
    scheme = parts.scheme.lower()
    if host.startswith("www."):
        host = host[4:]
    netloc = host
    if port is not None and port != _DEFAULT_PORTS.get(scheme):
        netloc = "%s:%d" % (host, port)
    if parts.username is not None:
        userinfo = parts.username
        if parts.password is not None:
            userinfo += ":" + parts.password
        netloc = userinfo + "@" + netloc
    path = parts.path.rstrip("/")
    query = urlencode(sorted(parse_qsl(parts.query, keep_blank_values=True)))
    return urlunsplit((scheme, netloc, path, query, ""))


def _norm_str(s):
    s = re.sub(r"\s+", " ", s).strip()
    if _HTTP_START.match(s):
        return _norm_url(s)
    return s


def _norm_value(v):
    if isinstance(v, dict):
        return {str(k): _norm_value(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_norm_value(x) for x in v]
    if isinstance(v, str):
        return _norm_str(v)
    return v


def input_key(tool_name, tool_input):
    """sha1 over the tool name and the normalised input."""
    norm = _norm_value(tool_input if tool_input is not None else {})
    blob = json.dumps(norm, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha1(("%s\n%s" % (tool_name, blob)).encode("utf-8", "replace")).hexdigest()


def _host(url):
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return None
    if host.startswith("www."):
        host = host[4:]
    return host or None


def says_no(text, short=800):
    """Whether a short result is the harness's own refusal (permission system, site list,
    the user's cancel), whatever tool brought it. A long text that mentions one is not."""
    t = text if isinstance(text, str) else ""
    if not t or len(t) > short:
        return False
    t = _NET_REFUSED.sub(" ", t.lower().replace("_", " "))
    return any(p.search(t) for p in _HARNESS_DENIED)


def page_says_no(text):
    """A refusal page: short, or opening with the harness's own words about the site."""
    t = (text if isinstance(text, str) else "")
    if len(t) > 1500:
        return False
    return bool(_SITE_NO.search(t.lower()[:400])) or (len(t) < 300 and says_no(t) and not _PLAIN_ERROR.search(t.lower())
                                                      and not re.search(r"\b(?:order|status|booking|permit|visa|claim)\b", t.lower()))


def service_of(tool_name, tool_input):
    """URL host when the input carries a web address, else the MCP server segment, else the tool name."""
    ti = tool_input if isinstance(tool_input, dict) else {}
    url = _str(ti.get("url"))
    if url:
        host = _host(url)
        if host:
            return host
    if tool_name.startswith("mcp__"):
        server, _ = _split_mcp(tool_name)
        return server
    return tool_name


def _command_output(payload):
    """True when the failure text is a program's own output (R5 sandbox code, a remote shell's run_command)."""
    tool = payload.get("tool_name")
    if not isinstance(tool, str) or not tool:
        return False
    if tool in _OUTPUT_TOOLS or _outcome.is_remote_shell(tool):
        return True
    try:
        return route_of(tool, payload.get("tool_input")) == "R5"
    except Exception:
        return False


def _error_head(text):
    import repair                                     # stdlib-only module, no import cycle
    return repair.error_head(text)


def err_class(payload):
    """Classify a PostToolUseFailure / PermissionDenied payload.

    Order matters: a denial is checked before any transient pattern, so a no is never read as retryable.
    For Bash / R5 and a remote shell's run_command only the harness's own denial wording counts (_HARNESS_DENIED);
    words like "refused" or "captcha" in a program's output class hard or transient.
    """
    if not isinstance(payload, dict):
        payload = {}
    if payload.get("hook_event_name") == "PermissionDenied":
        return "denied"
    text = payload.get("error")
    if text is None:
        return "unknown"
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False)
    text = _NET_REFUSED.sub(" ", text.strip()[:20000].lower().replace("_", " "))
    if not text:
        return "unknown"
    if not _command_output(payload):
        text = _error_head(text)                      # never classify quoted content
    if _command_output(payload):
        # "Exit code N" leads a failure of a command that ran: the rest is its own output, never a no.
        denied = () if _RAN.match(text) else _HARNESS_DENIED
    else:
        denied = _HARNESS_DENIED + [_CHECKED_NO] if _PLAIN_ERROR.search(text) else _DENIED_PATTERNS
    if any(p.search(text) for p in denied):
        return "denied"
    if any(p.search(text) for p in _TRANSIENT_PATTERNS):
        return "transient"
    return "hard"
