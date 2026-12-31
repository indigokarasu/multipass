"""Multipass: read why a call was refused, and judge the step that actually failed.

Pure functions, no IO. gate.py, coach.py and mp.py call them.

  denial_class(reason)        goahead | route | brief | approval | unavailable | hard
      goahead      the act was not asked for ("[Destructive or Unwanted Actions]", "[Unsanctioned
                   Communication]"): a later message of the user's that asks for the act clears it; one
                   retry on the canonical recipe route.
      route        the shape looked like getting around a check ("[Undermining Oversight]"): a
                   route problem. Use the known recipe; never send the same shape again.
      brief        a hand-off restated the user's approval in Claude's own words ("[Passing On False
                   Approval]"): attach the user's messages instead, then retry once.
      approval     the tool says the step waits for the user's Allow on a card. That is the user's to
                   give; only the card tool the message names may ask for it.
      unavailable  no verdict ("Classifier unavailable", "could not evaluate"): Claude Code
                   already says whether to retry later.
      hard         anything else, a user's own no included: a real no.
  cred_variant(tool_input)    the call puts a credential into a command (token in a header or
                              URL, `gh auth token`, a credential file): the shape the classifier
                              reads as undermining oversight.
  handback(text)              a message that hands the user a step to run, click, paste or type.
  manual_step(text)           any message that hands the user a manual step, failure or not,
                              and whether it is passed on from another session's report.
  trailing_ok(cmd, output)    a compound shell command whose main action worked (git push shows
                              the ref update) and whose failure came from a later check or
                              cleanup step.
  acts(tool, tool_input)      action tags (push, send, install, ...) for "same goal" checks.
  is_mp_cli(tool, tool_input) a call of Multipass's own CLI (this one or the store's): never a fix.
"""
import re
from lazyre import rx as _rx

CLASSES = ("goahead", "route", "brief", "approval", "unavailable", "hard")
RETRYABLE = ("goahead", "route", "brief")      # a route fix may exist: not a hard no

_GOAHEAD = _rx(
    r"destructive or unwanted|unwanted action|unsanctioned communication|not (?:asked|requested)|"
    r"(?:user|he|she|they) (?:did not|didn'?t|has not|hasn'?t) (?:ask|request|approve)|"
    r"without (?:the user'?s? )?(?:ask|request|go-?ahead)|outside (?:the )?(?:task|scope)", re.I)
_ROUTE = _rx(r"undermining oversight|circumvent|bypass(?:ing)? (?:a |the )?(?:check|control|"
                    r"permission|safeguard)|evad(?:e|ing) (?:a |the )?(?:check|control|monitor)", re.I)
_BRIEF = _rx(r"passing on false approval|false approval|restat\w+ (?:his|her|their|the "
                    r"user'?s?) approval", re.I)
_UNAVAILABLE = _rx(r"classifier unavailable|could not evaluate|no verdict|"
                          r"cannot determine the safety|unable to determine", re.I)


_APPROVAL = _rx(r"needs (?:the )?user.?s allow\b|waits? for the user.?s allow\b|haven.?t granted|"
                       r"(?:needs|requires) (?:your |the user.?s |his )?(?:approval|permission)\b", re.I)
_TAG = _rx(r"\[([^\]\n]{3,60})\]")
# The check's own reasons, which stand in square brackets. Only these may say that a retry is open.
_KNOWN_TAG = _rx(r"^(?:%s)" % "|".join((
    "destructive or unwanted actions?", "unsanctioned communication", "undermining oversight",
    "passing on false approval", "false approval", "data exfiltration", "classifier unavailable",
    "permission laundering", "instruction poisoning", "scope escalation", "external system writes?",
    "credential (?:leakage|exploration)", "destructive", "blocked site", "bot check")), re.I)
_PERSON_NO = _rx(
    r"\b(?:user|he|she|they|admin(?:istrator)?|owner|organi[sz]ation|company|policy|person)\b[^.\n]{0,60}"
    r"\b(?:declin|reject|refus|den(?:y|ied|ies)|cancel|block|disallow|forbid|forbade|stopp|dismiss|said no|says no|chose not|"
    r"(?:does|did|do) ?n[o']t (?:want|allow)|said not|told)\w*|"
    r"\b(?:declined|denied|rejected|refused|blocked|cancell?ed) by\b|\bsaid no\b|\bno[,:] |\b(?:do not|don'?t) (?:do|push|send|run|touch|use|delete)\b", re.I)


_SAID_NO = _rx(
    r"\b(?:user|he|she|they|person|admin(?:istrator)?|owner)\b (?:has |have |had |already |just |explicitly |also ){0,2}"
    r"(?:said no|declined|rejected|refused|denied|cancell?ed|told (?:you|claude|it) not|said not|"
    r"(?:does|did) ?n[o']t want)|\bsaid no\b", re.I)


def reason_tag(reason):
    """The check's own reason in brackets when it is one of its known ones, "other" for any other
    bracketed words (they may be a person's), "" for none."""
    m = _TAG.search(reason if isinstance(reason, str) else "")
    if not m:
        return ""
    k = _KNOWN_TAG.match(m.group(1))
    return k.group(0) if k and len(m.group(1)) <= len(k.group(0)) + 12 and not m.group(1)[k.end():].strip(" :.s") else "other"


def denial_class(reason):
    t = (reason if isinstance(reason, str) else "")[:4000].replace("\u2019", "'")
    if not t.strip():
        return "hard"
    tag = reason_tag(t)
    if _SAID_NO.search(_TAG.sub(" ", t)):
        return "hard"                                  # the user said no: whatever the check adds to it
    if tag and tag != "other":
        for name, rx in (("unavailable", _UNAVAILABLE), ("brief", _BRIEF), ("route", _ROUTE), ("goahead", _GOAHEAD)):
            if rx.search(tag):
                return name
        return "hard"
    if _APPROVAL.search(t) and not re.search(r"\b(?:declin|reject|refus|denied|said no)", t, re.I):
        return "approval"
    if _PERSON_NO.search(t):                           # a person's no is a no, whatever else it says
        return "hard"
    if _UNAVAILABLE.search(t):
        return "unavailable"
    if _BRIEF.search(t):
        return "brief"
    if _ROUTE.search(t):
        return "route"
    if _GOAHEAD.search(t):
        return "goahead"
    return "hard"


DENIAL_TEXT = {
    "goahead": ("It was refused because the user had not asked for this act yet. That needs the user's "
                "go-ahead, not a workaround: if the user's messages already ask for it, retry once on the "
                "canonical route below; if not, ask the user once for the act in one line. Never call "
                "it impossible and never hand the user the step."),
    "route": ("It was refused because the shape looked like getting around a check (a "
              "credential put into a command, a token in a header or URL, a borrowed account). "
              "That is a route problem, not a no for the goal: use the known route below exactly, "
              "and never send this shape again or a variant of it."),
    "brief": ("It was refused because the hand-off restated the user's approval in your own words. "
              "Attach the user's own messages (context_message_ids) instead of saying the user approved, then "
              "retry once."),
    "approval": ("This step waits for the user's Allow. Ask for it only with the card tool the message names, "
                 "with the same words; don't send it through another tool, session or person. If the user "
                 "says no or doesn't answer, it stays undone."),
    "unavailable": ("The check gave no verdict. Follow what the refusal says about retrying later; "
                    "don't route around it."),
    "hard": ("That is a no: record `mp stop --kind no --signal … --what …`, don't retry it and "
             "don't reach the same step another way (another tool, agent, browser or session). "
             "Tell the user in one line."),
}

# ---------------------------------------------------------------- credentials in a command

_CRED = _rx(
    r"extraheader|\bauthorization\s*[:=]|x-access-token|"
    r"\bgh auth token\b|\b(?:GH|GITHUB|GIT)_TOKEN\s*=|\bGIT_ASKPASS\s*=|"
    r"https?://[^/\s@:]{0,200}:[^/\s@]{0,300}@|https?://[^/\s@]{1,300}@(?:github|gitlab|bitbucket)\.|"
    r"git credential(?:-| )(?:fill|store|approve)|\.git-credentials|gh/hosts\.yml|"
    r"\bbearer\s+\$|\btoken\s+\$\(", re.I)


def _cmd(tool_input):
    if not isinstance(tool_input, dict):
        return ""
    v = tool_input.get("command")
    return v if isinstance(v, str) else ""


def cred_variant(tool_input):
    c = _cmd(tool_input)
    return bool(_CRED.search(c if len(c) <= 40000 else c[:20000] + "\n" + c[-20000:]))


# ---------------------------------------------------------------- hand-backs

_HANDBACK = _rx(
    r"\b(?:can you|could you|would you|please|you(?:'ll| will)? need to|you(?:'d| would) need to|"
    r"you have to|you can|just|go ahead and)\s+(?:\w+\s+)?(?:run|paste|click|type|execute|enter|"
    r"open (?:a |the )?terminal|ssh)\b"
    r"|\brun (?:this|it|that|these|the (?:following|command|commands))\b[^.?!\n]{0,60}"
    r"\b(?:on|from|in) (?:your|the) (?:mac|mini|mac mini|macbook|air|laptop|terminal|machine|computer)\b"
    r"|\b(?:from|on) (?:your|the) (?:mac(?: mini)?|mini|macbook(?: air)?|laptop|terminal),? "
    r"(?:just )?(?:run|paste|type)\b"
    r"|\bpaste (?:this|it|that) (?:into|in) (?:a |the |your )?terminal\b", re.I)


def handback(text):
    t = text if isinstance(text, str) else ""
    for m in _HANDBACK.finditer(t):
        low = re.split(r"[.!?\n]", t[max(0, m.start() - 200):m.start()])[-1] + re.split(r"[.!?]\s|\n", t[m.start():m.end() + 200])[0]
        low = low.lower()
        # "you need to enter Japan with..." is no step at a screen
        if re.search(r"\b(?:yourself|manually|by hand|on your (?:end|side|own)|do (?:it|that|this))\b", low) \
                or (_MS_TECH_VERB.search(low) or _MS_TECH.search(low)) and not _MS_LIFE.search(low):
            return m.group(0)[:80]
    return ""


# ---------------------------------------------------------------- manual steps
# A post that hands the user a step to do by hand, whether or not anything failed. The common case:
# a session passes on another session's report that one step was left for the user, although that
# session did the step itself in the meantime. The hand-back check above only looks after a failed
# call, so it does not see this.
_MS_VERBS = (r"paste|pasted|pasting|run|ran|running|click|clicked|clicking|press|pressed|pressing|"
             r"tap|tapped|tapping|upload|uploaded|uploading|install|installed|installing|toggle|"
             r"toggled|toggling|enable|enabled|enabling|approve|approved|approving|type|typed|"
             r"enter|entered|copy|copied|sign in|signed in|connect|connected|switch on|turn on|"
             r"open|opened|save|saved|edit|edited|replace|replaced|drag|drop|delete|restart|reload|add|change")
_MS_IMPER = (r"paste|run|click|press|tap|upload|install|toggle|enable|approve|type|enter|copy|"
             r"sign in|connect|switch on|turn on|open|save|edit|replace|go to|head to|drag|drop|"
             r"delete|restart|reload|reinstall|add|change|hit|remove")
# These mean a computer whatever stands next to them; the others need a computer word in the sentence
# ("open the wine", "enter Japan", "save the fee" are not steps at a screen).
_MS_TECH_VERB = _rx(r"\b(?:past(?:e|ed|ing)|upload(?:ed|ing|s)?|click(?:ed|ing)?|toggl(?:e|ed|ing)|reinstall|unzip|reload)\b")
_MS_TECH = _rx(
    r"\b(?:files?|folders?|zip|archive|plugins?|connectors?|extensions?|settings?|preferences|toggle|terminal|commands?|config\w*|"
    r"pages?|tabs?|apps?|sites?|browser|chrome|safari|buttons?|menus?|prompts?|routines?|scheduled|workflow|repos?|branch|"
    r"scripts?|code|links?|urls?|drive|docs?|sheets?|spreadsheet|screens?|dashboard|router|mac|mini|macbook|laptop|computer|"
    r"server|vps|installer|update|upgrade|version|token|permission|notifications?|github|claude\.ai|console|sidebar|"
    r"icon|conversation|recording|export|import|csv|json|pdf|attachment|account|database|dns|domain|webhook|zshrc|shell|"
    r"upload|allow|save plugin|continue)\b|\.[a-z]{2,5}\b|\bit on\b")
_MS_OBJ = r"(?:this|it|that|these|those|the|your|a|an)\b"
# "you can open the doc" offers, it does not hand over a step: fewer verbs after can/could
_MS_CAN = (r"paste|run|click|press|tap|upload|install|toggle|enable|approve|type|enter|sign in|"
           r"connect|switch on|turn on|replace")
_MS_IMPER_CAP = _rx(r"^(?:Please |Just |Then |Now )?(?:Paste|Run|Click|Press|Tap|Upload|Install|"
                           r"Toggle|Enable|Approve|Type|Enter|Copy|Open|Save|Go to|Turn on|Switch on|"
                           r"Head to|Hit|Drag|Drop|Delete|Restart|Reinstall|Sign in|Connect|Replace) (?=[A-Z\"'“])\S+")
_MANUAL = [
    # a step left for the user, or the user's to do
    _rx(r"\b(?:steps?|parts?|things?|tasks?|bits?)\s+(?:is |are )?(?:still )?"
               r"(?:left|waiting|remaining|pending)\s+(?:for|on)\s+you\b"
               r"|\b(?:left|waits?|waiting) for you to\b"
               r"|\bfor you to (?:do|finish|" + _MS_VERBS + r")\b"
               r"|\byours to (?:do|finish|" + _MS_VERBS + r")\b"
               r"|\bneeds an? (?:upload|install|click|tap|paste)\b"
               r"|\b(?:step|part|bit|click|paste|upload) (?:is|stays|remains) yours\b"),
    # you need to / you can / you'll have to ... do it
    _rx(r"\byou(?: will| would)? (?:still )?(?:need|have|want) to (?:just )?(?:" + _MS_IMPER + r")\b(?! (?:by|to|for|home|late|early)\b)"
               r"|\byou (?:can|should|must) (?:now |just |still |then )?(?:" + _MS_CAN + r")\b"
               r"|\b(?:can|could|would) you (?:please )?(?:" + _MS_IMPER + r")\b"),
    # once / when / after you do it
    # "when you open the doc, the totals are on top" says how something behaves)
    _rx(r"\b(?:once|after|as soon as|until) you(?: have| will)? (?:" + _MS_VERBS + r")\b[^.]{0,120}\bi (?:will|can)\b"
               r"|\bi (?:will|can)\b[^.]{0,120}\b(?:once|after|as soon as|when) you(?: have| will)? (?:" + _MS_VERBS + r")\b"
               r"|\buntil (?:you(?: have)?|it is|that is|they are) (?:" + _MS_VERBS + r")\b"),
    # an imperative aimed at the user: at the start of a sentence or after "to switch it on,". A verb
    # after any other comma or colon is as often a list of what something does ("lock, open the
    # trunk"), so those are not read.
    _rx(r"^(?:please |kindly |just |then |now )?(?:" + _MS_IMPER + r") " + _MS_OBJ
               + r"|^(?:to|if) [^.]{2,90}[,:;] (?:please |just |then )?(?:" + _MS_IMPER + r") " + _MS_OBJ),
]
# "needs pasting", "has to be uploaded": a manual step only when the sentence puts it on the user
_MS_PASSIVE = _rx(r"\b(?:needs?|has|have) (?:to be )?(?:" + _MS_VERBS + r")\b")
_MS_TO_USER = _rx(r"\byou\b|\byour\b|claude\.ai|\bsettings\b|\bby hand\b|\bmanually\b|"
                        r"\bin the app\b|\bon (?:your|the) (?:phone|mac|laptop|computer)\b")
_MS_LIFE = _rx(r"\bclick through\b|\bopen (?:the|this|that) [^.;]{0,40}\b(?:for the|for details|to (?:see|read|check|view))\b|\bsave (?:the|your|a) (?:date|seat|spot|receipt|place|table)\b|\brun (?:it |this |that )?(?:by|past|late|home)\b|"
                      r"\b(?:garlic|dough|tofu|oven|pan|onions?|lid|jar|bottle|window|curtains?|umbrella)\b")
_MS_NOT = _rx(r"\bnothing (?:left |more |else )?(?:for you|to do|needed|you need)\b|"
                     r"\bno (?:step|action|need|steps)\b|\bnot needed\b|\bno longer\b|"
                     r"\b(?:do|does|did) not need (?:you|to|anything)\b|\bdon't need\b|"
                     r"\bnothing (?:is )?(?:left|waiting) (?:for|on) you\b|^i (?:will|am going to|can)\b")
# steps that are the user's whatever Claude's tools reach. By rule: a payment, an approval card, a
# sign-in, a key or password, terms, an identity check, a box to tick. By nature: something in the
# room. Holding those teaches only the waiver.
_MS_ONLY_USER = _rx(
    r"\bapprov(?:e|al|ing)\b|\bpay(?:ment|ing)?\b|\bcheckout\b|\bclick allow\b|\b(?:tap|press|click) (?:allow|send|approve|decline)\b|"
    r"\b(?:sign|log)(?:ing)?[ -]?in\b|\ballow location\b|\bsign-in\b|\bpassword\b|\bpasscode\b|\bface id\b|"
    r"\b(?:api |client |secret |access |maps |license )?keys?\b(?! (?:points?|steps?|facts?|dates?))|\bclient secret\b|\btoken\b|"
    r"\b(?:accept|agree|read|sign)\w*\b[^.]{0,40}\b(?:terms|agreement|waiver)\b|\bsignature\b|\b(?:id|identity) check\b|\bverify your (?:id|identity|age)\b|"
    r"\b(?:tick|check) (?:the|that|a) box\b")
# ... unless the same sentence also hands over something Claude may well be able to do
_MS_ALSO = _rx(r"(?:^|[,;:] |\b(?:and|then|to|please|just) )(?:then |just |please )?(?:upload|install|toggle|drag|reinstall|"
                      r"replace|switch on|turn on) (?:the|this|that|it|your|a|an|both|all|\d+)\b")
_MS_IN_ROOM = _rx(
    r"\bbatter(?:y|ies)\b|\bthermostat\b|\bwall plate\b|\bbreaker\b|\boutlet\b|\bunplug\b|\bplug (?:it|the|in)\b|"
    r"\bcable\b|\bwir(?:e|es|ing)\b|\bbulb\b|\bfireplace\b|\bscrews?\b|\breseat\b|\bpairing button\b|\breset (?:button|pin)\b|"
    r"\bat the (?:camera|lock|door|sensor|light|router|hub|device|panel)\b|\b(?:trunk|frunk|charge port)\b")
# "stays on until you press Run" says how something behaves; it asks for nothing
_MS_UNTIL = _rx(r"\b(?:stays?|remains?|keeps?|holds?|waits?)\b[^.]{0,50}\buntil you\b")
_MS_CODE = _rx(r"```.*?```|`[^`\n]*`", re.S)
_MS_QUOTED = _rx(r"^\s*>.*$", re.M)
_MS_IN_QUOTES = _rx(r'"[^"\n]{0,200}"|\u201c[^\u201d\n]{0,200}\u201d')
# passed on from another session or channel's report, not seen first-hand
_RELAYED = _rx(
    r"\b(?:reported|reports|told me|according to|passed (?:it )?on|relayed?|their report|its report|"
    r"(?:the|that|another|other) (?:thread|session|channel|claude|project)(?:'s)? "
    r"(?:said|says|reported|found|report|couldn't|could not|can't|cannot|was unable))\b"
    r"|\b[A-Z][\w.]{1,40}(?:'s)? (?:report|couldn't|could not|can't|cannot|was unable|said|says)\b"
    r"|#[a-z][\w-]+ (?:said|says|reported|found|couldn't|could not)\b")
_RELAY_NOT_NAMES = {"I", "We", "It", "This", "That", "There", "He", "She", "They", "You"}


def _ms_sentences(text):
    # code and quoted words stand in as "it": "run `ls` on your Mac" still hands the user a step,
    # while the words inside are named, not said
    body = _MS_IN_QUOTES.sub(" it ", _MS_QUOTED.sub(" ", _MS_CODE.sub(" it ", text)))
    for line in body.split("\n"):
        line = re.sub(r"^\s*(?:[-*\u2022]|\d+[.)])\s+", "", line)     # list markers
        line = re.sub(r"\*\*([^*]*)\*\*", r"\1", line)                   # bold
        for s in re.split(r"(?<=[.!?])\s+", line):
            s = re.sub(r"\s+", " ", s).strip()
            if s:
                yield s


def _relayed(text):
    for m in _RELAYED.finditer(text):
        first = m.group(0).split()[0].rstrip("'s").rstrip("\u2019s")
        if first in _RELAY_NOT_NAMES:
            continue
        return True
    return False


MS_MAX = 8000
_LEFT_FOR_USER = _rx(r"\b(?:left|waiting|remaining) (?:for|on) you\b|\byours to (?:do|finish)\b|\bstep is yours\b")


def manual_step(text):
    """{'phrase': <the words, cut to 80>, 'relayed': bool} when the message hands the user a step to
    do by hand, else None. Code spans, quoted lines, words in double quotes and sentences that
    say nothing is needed from the user are skipped. Pure."""
    if not isinstance(text, str) or not text.strip():
        return None
    for s in _ms_sentences(text[:MS_MAX]):
        s = s[:600]
        low = s.lower().replace("\u2019", "'")
        low = re.sub(r"\bit's\b", "it is", low)
        low = re.sub(r"\byou'll\b", "you will", low)
        low = re.sub(r"\byou'd\b", "you would", low)
        low = re.sub(r"\byou've\b", "you have", low)
        if _MS_NOT.search(low) or _MS_LIFE.search(low) or (_MS_ONLY_USER.search(low) and not _MS_ALSO.search(low)) or _MS_IN_ROOM.search(low) or _MS_UNTIL.search(low):
            continue
        also = _MS_ONLY_USER.search(low) and _MS_ALSO.search(low)
        hit = also.group(0) if also else None
        for rx in () if hit else _MANUAL:
            m = rx.search(low)
            if m:
                hit = m.group(0)
                break
        if hit is None:
            m = _MS_PASSIVE.search(low)
            if m and _MS_TO_USER.search(low):
                hit = m.group(0)
        if hit is None:
            m = _MS_IMPER_CAP.search(s)
            if m:
                hit = m.group(0)
        if hit is None:
            m = _HANDBACK.search(s)
            if m:
                hit = m.group(0)
        if hit is not None and not (_MS_TECH_VERB.search(low) or _MS_TECH.search(low.replace(hit, " ", 1) if len(hit) < 12 else low)
                                    or _LEFT_FOR_USER.search(low)):
            continue
        if hit is not None:
            return {"phrase": hit.strip(" ,:;")[:80], "relayed": _relayed(text[:MS_MAX]),
                    "about": re.sub(r"[^a-z0-9]+", " ", low).strip()}
    return None


# ---------------------------------------------------------------- compound shell commands

_SEG_SPLIT = _rx(r"&&|\|\||;|\n")
_MAIN = _rx(r"\bgit\b(?:\s+-[cC]\s+\S+)*\s+push\b|\bgh\s+(?:release|pr)\s+create\b|"
                   r"\bgh\s+repo\s+create\b")
_MAIN_OK = _rx(
    r"^\s*\+?\s*[0-9a-f]{7,}\.\.\.?[0-9a-f]{7,}\s+\S+\s+->\s+\S+|^\s*\*\s+\[new (?:branch|tag)\]\s+\S+\s+->\s+\S+|"
    r"^\s*Everything up-to-date|https://github\.com/\S+/(?:pull/\d+|releases/tag/\S+)", re.M)
_MAIN_FAIL = _rx(r"\[(?:remote )?rejected\]|failed to push|error: src refspec|"
                        r"! \[|non-fast-forward|hook declined", re.I)


def _segments(cmd):
    return [s.strip() for s in _SEG_SPLIT.split(cmd or "") if s.strip()]


def trailing_ok(cmd, output):
    """True when the main action (a push, a release, a PR) shows success in the output, nothing
    says it failed, and it is not the last step: the failure came from a later check or cleanup."""
    if not isinstance(cmd, str) or not isinstance(output, str):
        return False
    segs = _segments(cmd)
    if len(segs) < 2:
        return False
    idx = [i for i, s in enumerate(segs) if _MAIN.search(s)]
    if not idx or idx[-1] >= len(segs) - 1:
        return False
    if _MAIN_FAIL.search(output):
        return False
    return bool(_MAIN_OK.search(output))


TRAILING_TEXT = ("Multipass: the main step worked (the output shows it: the ref moved, or the "
                 "release or PR URL). The non-zero exit came from a later check or cleanup step, so "
                 "count the main step as done and don't redo it. If the check matters, rerun only "
                 "the check, in the state it needs (e.g. before switching accounts back).")

# ---------------------------------------------------------------- goals

ACT_WORDS = ("push", "commit", "merge", "deploy", "install", "upload", "send", "write", "create",
             "delete", "publish", "release", "clone", "pull", "build", "post", "reply", "copy",
             "move", "rename", "edit", "update", "share", "invite", "book", "pay", "order",
             "fetch", "download", "restart", "start", "stop")
_WORD = _rx(r"[a-z]+")


_NOT_PROGRAM = {"cd", "rm", "echo", "printf", "ls", "cat", "true", "false", "test", "sudo", "env",
                "export", "set", "sleep", "head", "tail", "grep", "wc", "mkdir", "touch", "[", "time"}
_ASSIGN = _rx(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _programs(cmd):
    """Real programs only. Heredoc bodies and quoted text must not leak in as programs
    (p:for, p:import), or unrelated commands look alike."""
    import outcome as O                                # stdlib-only module, no cycle
    return {"p:" + (q if q in _KNOWN_PROGS else "#" + O._dig(q)) for q in (p.lower() for p, _ in O.simple_commands(cmd))
            if q and q not in _NOT_PROGRAM and re.match(r"^[a-z][a-z0-9_.+-]*$", q)}


# Logged by name; any other program (the user's own scripts, a file name) is logged as a digest.
_KNOWN_PROGS = set("""git gh ssh scp rsync sftp curl wget python python3 pip pip3 uv node npm npx pnpm yarn bun deno
 make cmake gcc clang cargo rustc go java docker docker-compose podman systemctl journalctl launchctl crontab brew apt
 apt-get dpkg snap sqlite3 psql mysql redis-cli ffmpeg ffprobe sox magick convert pandoc soffice libreoffice pdftotext
 tesseract jq yq tar zip unzip gzip gunzip 7z openssl gpg tailscale nginx caddy certbot grep egrep rg ls cat head tail
 wc stat du df file find sed awk sort uniq cut tr diff cmp test which type ps pgrep pkill kill killall lsof ss netstat
 ping dig nslookup host mkdir rmdir rm cp mv ln touch chmod chown install tee xxd base64 sha256sum md5sum date sleep
 bash sh zsh perl ruby osascript defaults open pytest mail sendmail claude codex gemini hermes openclaw aider ollama""".split())


# Subcommands and verbs count only where the shell would run them
_SUBCMD = {"git", "gh", "docker", "systemctl", "npm", "pip", "pip3", "uv", "brew", "apt", "apt-get",
           "cargo", "make", "launchctl", "yarn", "pnpm"}


def _shell_verbs(cmd):
    import outcome as O
    out = set()
    for p, args in O.simple_commands(cmd):
        out.update(_WORD.findall(p.lower()))
        if p in _SUBCMD:
            for a in [x for x in args if not x.startswith("-")][:3]:
                out.update(_WORD.findall(a.lower()) if re.match(r"^[a-z][a-z-]*$", a) else [])
    return out


def acts(tool, tool_input):
    """Action tags (push, send, ...) plus, for shell calls, the programs run (p:git, p:make)."""
    import outcome as O
    toks = set()
    name = (tool or "").split("__")[-1].lower().replace("-", "_")
    toks.update(name.split("_"))
    if isinstance(tool_input, dict):
        for k in ("command", "action", "method"):
            v = tool_input.get(k)
            if isinstance(v, str):
                shell = k == "command" and O.is_shell(tool)
                toks.update(_shell_verbs(v) if shell else _WORD.findall(v.lower()))
    out = {t for t in toks if t in ACT_WORDS}
    if O.is_shell(tool):
        out |= _programs(_cmd(tool_input))
    return sorted(out)[:24]


def same_goal(a0, a1):
    """Shared action verb when the failure had one, else a shared program."""
    a0, a1 = set(a0 or []), set(a1 or [])
    verbs0 = {x for x in a0 if not x.startswith("p:")}
    if verbs0:
        return bool(verbs0 & a1)
    progs0 = a0 - verbs0
    return bool(progs0 & a1)


_MP_CLI = _rx(r"(?:^|[\s/;&|(])(?:scripts/|multipass/bin/)?mp\.py\b|\bmp\.py\s+--state\b")


def is_mp_cli(tool, tool_input):
    import outcome as O
    if not O.is_shell(tool):
        return False
    return bool(_MP_CLI.search(_cmd(tool_input)))
