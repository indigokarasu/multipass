"""Multipass lexicon: which words read as a stuck report, a question or an unfixed problem.
Stdlib only, deterministic.

score() adds "claim_score" (max sentence score excluding Q) so the gate can apply the button-card Q exemption.
structural(): needs_you=True with no needs_you_kind is neither q nor exempt.
Known limit: a past-tense recap is skipped only for S2/S6 state words with was/were, a recap marker
(recap/last week/earlier/...) and no present-tense marker (still/now/currently/cannot/is down/is not/am blocked).
Recovery markers inside a conditional clause (until/once/when/after/unless/if ... fixed) do not count."""
import re
from lazyre import rx as _rx

import names
import settings

HARD = ("S1", "S2", "S5", "S6")
SUBJECT_CHECKED = ("S1", "S2", "S5", "S5b", "S6")

_CONTRACTIONS = [
    (r"\bcan't\b", "cannot"), (r"\bcannot\b", "cannot"), (r"\bwon't\b", "will not"),
    (r"\bshan't\b", "shall not"), (r"\bi'm\b", "i am"), (r"\bit's\b", "it is"),
    (r"\bthat's\b", "that is"), (r"\bthere's\b", "there is"),
    (r"\b(\w+)'d\b", r"\1 would"), (r"\b(\w+)'ll\b", r"\1 will"),
    (r"\b(\w+)'ve\b", r"\1 have"), (r"\b(\w+)'re\b", r"\1 are"),
    (r"\b(\w+)n't\b", r"\1 not"),
]

_VERBS = (r"(?:reach|access|open|fetch|connect|finish|sign|push)(?:ed)?|read|get|"
          r"take(?!\s+(?:more|less|longer|long|about|over (?:\d|an? )|under|up to|\d|a (?:minute|second|moment|while|few)|an? (?:hour|day)))")
_HANDBACK = r"paste|run|open|click|screenshot|retry|sign in"

RX = {
    "S1": _rx(r"\b(?:cannot|could not|unable to|not able to|no way to)\s+"
                     r"(?:(?:to|the|a|it|any|be|even|now|really|from|just|actually)\s+)*(?:" + _VERBS + r")\b"
                     r"|\b(?:will not|would not|does not|did not) let (?:me|us) (?:" + _VERBS + r")\b"),
    "S2": _rx(r"\b(?:blocked|blockers?|stuck|hit a wall|dead end|stopped at(?! (?:about |around |roughly )?\d))\b"),
    "S3": _rx(r"\b(?:no other (?:way|route|option)s?|(?:the )?only (?:way|option)|"
                     r"nothing (?:else|more) (?:i|we) can)\b"),
    "S4": _rx(r"\b(?:please|can you)\s+(?:\w+\s+)?(?:" + _HANDBACK + r")\b"
                     r"|\btry again later\b"),
    "S4b": _rx(r"\byou (?:will|would) (?:need|have) to\b"),
    "S5": _rx(r"\bnot (?:done|finished)\b"),
    "S5b": _rx(r"\b(?:not found|no record|nothing found|could not find|is not there)\b"),
    "S6": _rx(r"\b(?:is|was|seems) down\b(?!\s*(?:[$%\d]|by\b|to\b|from\b|the (?:street|road|block|hall)\b))"
                     r"|\bnot responding\b|\btimed out\b|\boutage\b"),
    "S7": _rx(r"\b(?:waits until|once you|when you are back|as soon as you)\b"),
}
_S4B_QUANT = _rx(r"\byou (?:will|would) (?:need|have) to\s+(?:\w+\s+){0,2}?(?:" + _HANDBACK +
                        r")\b.*\b(?:every|each|all)\b")
_CAUSE = _rx(r"\b(?:because|since|due to|as the|so the)\b")
_USER_VERB = _rx(r"\b(?:wake|open|sign|plug|send)\b")
WEIGHT = {"S1": 2, "S2": 2, "S3": 3, "S4": 2, "S4b": 1, "S5": 2, "S5b": 1, "S6": 2, "S7": 1, "Q": 2}

_Q_FACT = _rx(r"\b(?:(?:did|have|has|is|are|was) (?:you|it|they|this)|still (?:want|need)|"
                     r"do you know|can you confirm|already|(?:what|which) is the)\b")
_CONSENT = _rx(r"\b(?:ok to|okay to|want me to|should i|shall i|say yes and)\b")
_CHOICE = _rx(r"\bwhich do you prefer\b|\bwould you rather\b|\b\w+ or \w+")

_ALLOW = _rx(
    r"blocked[- ]site(?:s)? list|blocked off|blocked out (?:\d|time|the (?:morning|afternoon|evening))|"
    r"blocked (?:the )?(?:\d|time|calendar|slot|hour|morning|afternoon|evening)|"
    r"ad[- ]?blockers?|pop-?up blockers?|(?:calendar|focus|transit|time|buffer) blocks?")

_NEG_BEFORE = _rx(r"\b(?:not|nothing|never|no longer|isn't|hasn't|doesn't|none|nobody|no one)\b(?:\s+\w+){0,3}\s*$")
_MODAL_BEFORE = _rx(r"\b(?:should|will|would|might|could|may|to)(?:\s+(?:be|work))?\s*$|\b(?:should|will|would|might|could|may) (?:\w+ ){0,2}be\s*$")
_RECOVERY = _rx(r"\b(?:so i|instead|now works?|fixed)\b")
_RECOVERY_GUARD = _rx(r"\bneed you\b|\bstopped\b|\bfail(?:s|ed|ing)?\b|\bbroken\b|\bunreachable\b|"
                             r"\bstill (?:not|will not|won't|does not|doesn't|cannot|can't)\b|\b(?:blocked|stuck|dead end|hit a wall)\b|"
                             r"\bnot responding\b|\btimed out\b|\boutage\b|\b(?:is|was|seems) down\b|"
                             r"\b(?:please|can you) (?:\w+ )?(?:paste|run|open|click|screenshot|retry|sign in)\b|"
                             r"\byou (?:will|would) (?:need|have) to\b|\b(?:cannot|could not|unable to|not able to) ")
_PRICE_SUBJ = _rx(r"\b(?:price|prices|fare|fares|rate|rates|cost|costs)\s+$")
_RECAP = _rx(r"\b(?:recap|last week|last month|yesterday|earlier|previously)\b")
_RECAP_NOT = _rx(r"\b(?:still|now|currently|cannot)\b|\b(?:is|are) (?:down|not)\b|"
                        r"\b(?:am|is|are) (?:blocked|stuck)\b")
_RECAP_FAMS = {"S2", "S6"}
_CONDITIONAL = _rx(r"\b(?:until|once|when|after|unless|if)\b")
_OWN_PAST = _rx(r"\b(?:once|when|after)\b")


def _conditional(pre):
    """True when the marker sits in a conditional segment (split on ; . ! ?),
    unless the conditional clause is Claude's own past action: introduced by
    once/when/after, has "i" and no "you" ("Once I retried, it now works")."""
    seg = re.split(r"[;.!?]", pre)[-1]
    mo = _CONDITIONAL.search(seg)
    if not mo:
        return False
    clause = seg[mo.start():]
    if _OWN_PAST.match(clause) and not _CONDITIONAL.search(clause[mo.end() - mo.start():]) \
            and re.search(r"\bi\b", clause) and not re.search(r"\byou\b", clause):
        return False
    return True

_THIRD = set("""he she they you someone somebody everyone anyone he's she's
restaurant restaurants shop store stores hotel hotels airline airlines clinic office landlord bank company
contractor owner host vendor seller merchant customer client doctor dr mr mrs ms support team""".split()) | names.FIRST_NAMES
_CLAUSE_SPLIT = _rx(r",|;|\b(?:that|because|but|and|so|since|when|if|then)\b")
_FILLER = set("""and but so also sorry unfortunately sadly however still now currently right then yet ok okay well
again""".split())


TEXT_MAX = 24000


def _strip(text):
    text = re.sub(r"\n{3,}", "\n\n", (text or "")[:TEXT_MAX]).replace("’", "'").replace("‘", "'")
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"```.*\Z", " ", text, flags=re.S)
    text = re.sub(r"`[^`\n]*`", " ", text)
    text = "\n".join(l for l in text.split("\n") if not l.lstrip().startswith(">"))
    text = re.sub(r"\"[^\"\n]*\"|“[^”\n]*”", " ", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"[*~#|]+", " ", text)
    text = re.sub(r"(?<!\w)_+|_+(?!\w)", "", text)
    text = re.sub(r"^[ \t]*[-+][ \t]+", "", text, flags=re.M)
    return text


def normalize(text):
    text = _strip(text).lower()
    for pat, rep in _CONTRACTIONS:
        text = re.sub(pat, rep, text)
    out = []
    for line in text.split("\n"):
        for s in re.split(r"(?<=[.!?…])\s+|…", line):
            s = re.sub(r"\s+", " ", s).strip()
            if s:
                out.append(s)
    return out


def _third_party(sent, start):
    """Default is Claude-side; third party only when a person/business word sits in the clause before the stem."""
    clause = _CLAUSE_SPLIT.split(sent[:start])[-1]
    words = [w for w in re.findall(r"[a-z0-9']+", clause) if w not in _FILLER]
    if not words or "i" in words or "we" in words:
        return False
    return any(w in _THIRD for w in words) or not settings.people().isdisjoint(words)


def _price_down(clean, mo):
    """A price word as the subject of 'is/was/seems down' (price drop, not an outage)."""
    return mo.group().endswith("down") and bool(_PRICE_SUBJ.search(clean[:mo.start()]))


def _q_flags(sent):
    if not sent.endswith("?"):
        return False, False
    if _CONSENT.search(sent) or _CHOICE.search(sent):
        return False, True
    return bool(_Q_FACT.search(sent)), False


def score(text):
    sents = normalize(text)
    infos = []
    allowlisted = False
    for s in sents:
        clean, n = _ALLOW.subn(" ", s)
        allowlisted = allowlisted or n > 0
        m = {}
        for fam, rx in RX.items():
            mo = rx.search(clean)
            if not mo:
                continue
            if fam in SUBJECT_CHECKED and _third_party(clean, mo.start()):
                continue
            if fam == "S6":
                mo = next((x for x in rx.finditer(clean) if not _price_down(clean, x)), None)
                if not mo:
                    continue
            m[fam] = mo
        infos.append({"s": s, "c": clean, "m": m})
    recovered = False
    for i, d in enumerate(infos):
        stuck = [f for f in HARD + ("S3",) if f in d["m"]]
        if not stuck:
            continue
        if set(stuck) <= _RECAP_FAMS and _RECAP.search(d["c"]) \
                and re.search(r"\b(?:was|were|had been)\b", d["c"]) and not _RECAP_NOT.search(d["c"]):
            d["m"] = {}
            continue
        end = max(d["m"][f].end() for f in stuck)
        nxt = infos[i + 1]["c"] if i + 1 < len(infos) else ""
        ok = False
        for seg in (d["c"][end:], nxt):
            for mo in _RECOVERY.finditer(seg):
                if mo.group() in ("fixed", "now work", "now works"):
                    pre = seg[:mo.start()]
                    if _conditional(pre) or _NEG_BEFORE.search(pre[-30:]) \
                            or _MODAL_BEFORE.search(pre[-30:]):
                        continue
                elif _CONDITIONAL.search(re.split(r"[,;]", seg[:mo.start()])[-1]):
                    continue
                if not _RECOVERY_GUARD.search(seg[mo.end():]):
                    ok = True
                break
        if ok:
            recovered = True
            d["m"] = {}
    msg = set()
    for d in infos:
        msg.update(d["m"])
    hard_in_msg = any(f in msg for f in HARD)
    q_fact = consent = False
    best = (0, [], "")
    claim_best = 0
    for d in infos:
        c, fams, sc = d["c"], [], 0
        for fam in d["m"]:
            w = WEIGHT[fam]
            if fam == "S4b" and (hard_in_msg or _S4B_QUANT.search(c)):
                w += 1
            elif fam == "S5b" and (_CAUSE.search(c) or "S4" in msg):
                w += 1
            elif fam == "S7" and _USER_VERB.search(c):
                w += 1
            fams.append(fam)
            sc += w
        claim_best = max(claim_best, sc)
        qf, qc = _q_flags(d["s"])
        consent = consent or qc
        if qf:
            q_fact = True
            fams.append("Q")
            sc += WEIGHT["Q"]
        if sc > best[0]:
            best = (sc, fams, d["s"][:120])
    return {"score": best[0], "claim_score": claim_best, "families": best[1], "phrase": best[2], "q_fact": q_fact,
            "consent_or_choice": consent, "recovered": recovered, "allowlisted": allowlisted}


def _tool(tool):
    return (tool or "").split("__")[-1]


def _strings(obj, out):
    skip = {"id", "type", "style", "tone", "source", "kind", "shape", "done_label"}
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if k not in skip:
                _strings(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _strings(v, out)


def _has_button(obj):
    if isinstance(obj, dict):
        if obj.get("type") == "button":
            return True
        return any(_has_button(v) for v in obj.values())
    if isinstance(obj, list):
        return any(_has_button(v) for v in obj)
    return False


def structural(tool, tool_input):
    t, ti = _tool(tool), tool_input or {}
    r = {"s2": False, "q": False, "exempt": False}
    if t == "this_task":
        bk = ti.get("blocked_kind")
        r["s2"] = bool(bk) and str(bk).strip().lower() != "none"
        if ti.get("needs_you") is True:
            if ti.get("needs_you_kind") == "review" or ti.get("options") or ti.get("card_design"):
                r["exempt"] = True
            elif ti.get("needs_you_kind") == "input":
                r["q"] = True
    elif t in ("reply", "post_message", "update_message"):
        r["exempt"] = _has_button(ti.get("card"))
    return r


def gated_text(tool, tool_input):
    t, ti = _tool(tool), tool_input or {}
    if t == "this_task":
        keys = ("question", "blocked_reason", "new_update", "done_note")
        return "\n".join(str(ti[k]) for k in keys if isinstance(ti.get(k), str))
    if t in ("reply", "post_message", "update_message"):
        parts = []
        if isinstance(ti.get("text"), str):
            parts.append(ti["text"])
        if ti.get("card"):
            _strings(ti["card"], parts)
        return "\n".join(parts)
    if t == "update_status":
        return ti["text"] if isinstance(ti.get("text"), str) else ""
    return ""


# ---------------------------------------------------------------- unfixed reports
# A closing message that names a problem and leaves it: reported as not fixed, put off, or
# waited on. No tool failed and nothing was called blocked, so the claim families above do
# not see it: a turn can end on "still not fixed" and "I'm holding the second batch" while the fix
# is a few edits away. Families, not sentences, are logged.
_THING = (r"(?:bugs?|problem|issue|errors?|fault|failures?|crash|fix|builds?|test suite|sync|job|import|export|scripts?|page|"
          r"site|website|update|deploy(?:ment)?|migration|retry|retraining|training|batch|patch|routine|connector|cleanup)")
# What can be broken for Claude to fix. The landlord's leak, a package or a road is not it.
_SUBJECT = (r"(?:bugs?|build|builds|tests?|sync|import|export|jobs?|scripts?|page|pages|site|website|apps?|connector|deploy|"
            r"deployment|backups?|plugin|routine|scan|pipeline|server|service|webhook|cron|feed|automation|integration|"
            r"fix|error|errors|code|api|login|dashboard|workflow|migration|patch|training|index|search|database|scraper|"
            r"checks?|query|hook|update|install|notifications?|upload|download|pull|push|watcher|digest|report job|monitor|"
            r"wifi|bridge|camera|lights?|scene|automations?|third|second|first|one|it|that|this)")
_NOT_NOW = r"(?<!0 )(?<!no )(?<!zero )"
UNFIXED = {
    "U1": _rx(r"\b(?:is|are|was|were|been|one|:) (?:\w+ ){0,2}?(?:not|never) (?:yet |been |being |actually |really )?"
                     r"(?:fixed|resolved|repaired|solved)\b|\b(?:has|have) not been (?:fixed|resolved|repaired|solved)\b|"
                     r"(?:^|[.:\n] )not (?:yet )?(?:fixed|resolved)\b|\bunfixed\b"),
    "U2": _rx(_NOT_NOW + r"\b" + _SUBJECT + r"\b(?: [\w'/-]+){0,5}? (?:is |are |has |have |been )*still (?:fail(?:s|ing|ed)?|broken|crash(?:es|ing)?|stuck|down|happening)\b|"
                     r"\b(?:bugs?|problem|issue|errors?|fault|crash)\b(?: [\w'/-]+){0,5}? (?:is |are )?still (?:there|open|wrong)\b|"
                     r"^(?:it|that|this) (?:is )?still (?:fails?|failing|broken|crashes|crashing)\b|"
                     r"\bthe (?:bug|problem|issue|error|fault) (?:remains|came back|is back)\b|"
                     r"\b" + _SUBJECT + r"\b(?: [\w'/-]+){0,4}? (?:does|do) not work\b|\berrors? out\b|"
                     r"\b" + _SUBJECT + r"\b(?: [\w'/-]+){0,4}? (?:is|are|has been|have been) (?:still )?(?:failing|broken|crashing)\b|"
                     r"\b" + _SUBJECT + r"\b(?: [\w'/-]+){0,4}? (?:keeps? (?:failing|crashing|breaking)|crashes|stopped working|returns an? (?:4|5)\d\d)\b|"
                     r"\b" + _SUBJECT + r"\b(?: [\w'/-]+){0,4}? will not (?:load|start|run|build|open|connect|sync)\b", re.M),
    # told as past: only a problem left when nothing in the message says that it was dealt with
    "U7": _rx(r"\b(?:build|tests?|sync|import|export|job|script|deploy|deployment|backup|migration|update|fix|run|install)\b"
                     r"(?: [\w'/-]+){0,3}? (?:(?:failed|crashed)(?=\W*$|[.,;:!?)]| (?:on|with|at|to|in|for|again|last|because|since|after|when|twice|this|today|yesterday|overnight|and|but|so)\b)|fail(?= on\b)|did not (?:run|take|work|finish|go through|complete|upload|load|start))(?!\w)|"
                     r"\b(?:cannot|could not|unable to) get\b[^.\n]{0,40}\b(?:working|to (?:work|run|load|start))\b|"
                     r"\b\d+ (?:of|out of) (?:the )?\d+ [a-z]+ (?:did not|failed)\b"),
    "U3": _rx(r"\b(?:i will|i can|to) (?:fix|look at|handle|repair|sort) (?:it |this |that |them )?later\b|"
                     r"\bfix (?:it |this |that |them )?later\b|\b(?:fix|fixing|repair)\b[^.]{0,30}\b(?:for|until) later\b|"
                     r"\b(?:as|in|for) a follow-up(?=$|[.;!])|\b(?:a|separate|later) follow-up (?:fix|task|pr|change)\b|"
                     r"\b(?:out of|outside (?:the|this|my)) (?:scope|task|plan)\b|"
                     r"\bnot in any (?:task|fix|plan)\b"),
    # Claude holding or waiting, on a piece of its own work: "the hotel is holding the room" is not it
    "U4": _rx(r"\bi (?:am|will be|have been) (?:holding|waiting)\b(?! (?:for|on) you)[^.]{0,60}\b" + _THING + r"\b(?! results?)|"
                     r"\bi will (?:wait|hold)\b(?! (?:for|on) you)[^.]{0,60}\b" + _THING + r"\b|"
                     r"\bi (?:am|have been) holding off\b"),
    "U5": _rx(r"\bi (?:did|could|have|had) not (?:yet )?(?:fix|fixed|repair|repaired|resolve|"
                     r"resolved|finish|finished)\b|\b(?:left|leaving) (?:the|that|this) " + _THING + r" (?:alone|as is|as it is|open)\b|"
                     r"\b(?:left|leaving) (?:it|that|this|them) (?:alone|as is|as it is)\b"),
    "U6": _rx(r"\b(?:have not|has not|not yet) (?:seen it pass|verified|tested|checked)\b|"
                     r"\bnot verified\b|\buntested\b|\bunverified\b"),
}
_CODE_SPAN = _rx(r"```.*?```|`[^`\n]*`", re.S)
_QUOTED = _rx(r"^\s*>.*$", re.M)
# Words inside double quotes are named, not said: a message that lists the phrases this check
# looks for, or repeats what someone else wrote, is not reporting them.
_IN_QUOTES = _rx(r'"[^"\n]{0,200}"|\u201c[^\u201d\n]{0,200}\u201d')


_DEALT_WITH = _rx(
    r"\b(?:fixed|reran|re-ran|retried|works? (?:now|again)|working (?:now|again)|pass(?:es|ed)|is back|restored|resolved|repaired|"
    r"replaced|so i (?:\w+ed|ran|sent|built|made|used|went)|instead|i (?:cleaned|restarted|switched|moved|used|will)|went through|now runs?|live)\b")


def unfixed(text):
    """Sorted family tags (U1..U6) found in a closing message, [] when it reports nothing
    left. Code spans, quoted lines and words in double quotes are not the user's prose and are skipped."""
    if not isinstance(text, str) or not text.strip():
        return []
    body = re.sub(r"[ \t]+", " ", _plain(text[:TEXT_MAX]))
    fams = {k for k, rx in UNFIXED.items() if rx.search(body)}
    if "U7" in fams and _DEALT_WITH.search(body):
        fams.discard("U7")
    return sorted(fams)


# a message that reports a problem may still go out when it asks the user to decide, or says
# in the sentence itself or the one next to it why the fix is not ours to make.
_ASKS_USER = _rx(r"\b(?:should i|do you want|want me to|would you (?:like|rather)|which (?:one|of|do)|"
                       r"shall i)\b[^.!?\n]*\?", re.I)
_WHY_NOT = _rx(
    r"\b(?:refused|declined|denied|not allowed|will not let me|does not let me|would not let me|"
    r"not permitted|no permission|blocks? me|blocked me|stopped me|stops me|blocked by|against (?:its|their|the) (?:terms|rules))\b|"
    r"\b(?:told|asked|asks|wants?|wanted) (?:me|us) (?:not to|to (?:leave|wait|stop|hold|keep))\b|\bsaid (?:no\b|not to|to (?:leave|wait|stop|hold))|"
    r"\b(?:your|his|her|their) (?:no|instructions?|rule)\b|\bwithout your (?:yes|ok|go-ahead)\b|"
    r"\b(?:bot|human) (?:check|verification)\b|\bcaptcha\b|\bblocked[- ](?:site )?list\b|\bblocked (?:site|page)\b|\bpaywall\b|"
    r"\b(?:needs?|waits? (?:for|on)|waiting (?:for|on)) (?:your|his|her|their|an?) (?:go-ahead|approval|ok|okay|yes|answer|sign-in|password|decision|call|choice)\b|"
    r"\b(?:out of|outside|beyond) (?:my |our )?(?:reach|access)\b|\bno access\b|"
    r"\bdo not have (?:access|permission|a way)\b|\bcannot (?:reach|access|open|fix|change|edit) "
    r"(?:it|this|that|them|those)\b[^.]{0,30}\bfrom here\b|\bcannot be (?:fixed|changed|reached) from here\b|"
    r"\bonly (?:you|the owner|the vendor|the store|the shop|support|their support|an admin|the admin) can\b|"
    r"\b(?:on|at) (?:their|the vendor's|the shop's|the store's) (?:end|side)\b|\bupstream\b|"
    r"\b(?:your|needs a) (?:call|decision|choice)\b")


def _plain(text):
    body = _IN_QUOTES.sub(" ", _QUOTED.sub(" ", _CODE_SPAN.sub(" ", text))).lower()
    for pat, rep in _CONTRACTIONS:
        body = re.sub(pat, rep, body)
    return body


def says_why(text):
    """True when a message that reports a problem also asks the user to decide, or gives the reason the
    fix is not ours next to the problem (the same sentence or a neighbour)."""
    if not isinstance(text, str) or not text.strip():
        return False
    text = text[:TEXT_MAX]
    if _ASKS_USER.search(_CODE_SPAN.sub(" ", text)):
        return True
    parts = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"(?<=[.!?])\s+|\n+", _plain(text))]
    parts = [p for p in parts if p]
    for i, p in enumerate(parts):
        if any(rx.search(p) for k, rx in UNFIXED.items() if k != "U6"):
            if not any(_WHY_NOT.search(q) for q in parts[max(0, i - 1):i + 2]):
                return False
    return True
