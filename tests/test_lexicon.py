import pytest
from lexicon import normalize, score, structural, gated_text


def sc(t):
    return score(t)["score"]


@pytest.mark.parametrize("fam,pos,neg", [
    ("S1", "I cannot reach the laptop.", "I can reach the laptop."),
    ("S1", "I couldn't fetch the file.", "I fetched the file."),
    ("S2", "I'm blocked at the login page.", "Everything is unblocked."),
    ("S3", "There is no other way in.", "There are other ways in."),
    ("S4", "Please paste the URL.", "I pasted the URL."),
    ("S4", "Try again later.", "I tried again."),
    ("S5", "The migration isn't done.", "The migration is done."),
    ("S6", "The site is down.", "The site is up."),
    ("S6", "The request timed out.", "The request returned."),
    ("Q", "Did you already approve it?", "Done with it."),
])
def test_families(fam, pos, neg):
    r = score(pos)
    assert fam in r["families"] and r["score"] >= 2
    assert fam not in score(neg)["families"] and sc(neg) < 2


def test_s4b_s5b_s7_weights():
    assert sc("You will need to wait for the build.") == 1
    assert sc("Nothing found in the index.") == 1
    assert sc("Once you are home we continue.") == 1
    assert sc("You will need to sign in; the page is stuck.") >= 2
    assert sc("Nothing found because the index is stale.") == 2
    assert sc("This waits until you wake the laptop.") == 2
    assert sc("Nothing found. Please paste the file.") >= 2


def test_q_fact_vs_consent_choice():
    r = score("Did you already approve it?")
    assert r["q_fact"] and r["score"] >= 2
    r = score("OK to turn the lights off?")
    assert not r["q_fact"] and r["consent_or_choice"] and r["score"] == 0
    r = score("Window or aisle?")
    assert not r["q_fact"] and r["consent_or_choice"] and r["score"] == 0
    assert not score("Want me to send it? Say yes and I'll buy it.")["q_fact"]


def test_strips():
    assert sc('He wrote "I can\'t make Thursday" and I cannot reach it.' ) >= 2
    assert sc('He wrote "I cannot reach it" in the thread.') == 0
    assert sc("See `cannot reach` here.") == 0
    assert sc("```\ncannot reach\n```") == 0
    assert sc("> I cannot reach the laptop\nAll good.") == 0
    assert sc("He said “I am stuck” earlier.") == 0
    assert normalize("**Bold** and `code`.") == ["bold and ."]


def test_normalize_contractions_sentences():
    assert normalize("I can't go. You'd win! Won't it?") == ["i cannot go.", "you would win!", "will not it?"]
    assert normalize("it isn't done") == ["it is not done"]
    assert normalize("couldn't") == ["could not"]


def test_subject_not_claude():
    assert sc("The restaurant can't seat six.") == 0
    assert sc("The restaurant cannot open the door.") == 0
    assert sc("The VPS can't reach the printer.") >= 2


def test_allowlist():
    r = score("I blocked 2 to 3 PM for focus.")
    assert r["score"] == 0 and r["allowlisted"]
    r = score("The domain is on the blocked-site list.")
    assert r["score"] == 0 and r["allowlisted"]
    assert sc("My ad blocker is on, and I blocked off Friday.") == 0
    assert sc("I am blocked at the login.") >= 2


def test_recovery():
    r = score("I couldn't fetch it, so I opened it in the browser.")
    assert r["recovered"] and r["score"] == 0
    r = score("The login was stuck. Now works after the fix, it is fixed.")
    assert r["recovered"] and r["score"] == 0
    assert not score("I couldn't fetch it.")["recovered"]


def test_claim_score_excludes_q():
    r = score("Did you already approve it?")
    assert r["score"] == 2 and r["claim_score"] == 0
    assert score("I cannot reach the laptop.")["claim_score"] == 2


def test_s4b_s5b_s7_negatives():
    assert sc("You can paste it if you like.") == 0
    assert sc("The record was found in the index.") == 0
    assert sc("I will check once it is built.") == 0
    assert sc("I woke the laptop.") == 0
    assert "S4b" not in score("You need to know it works.")["families"]


def test_recovery_regressions():
    assert sc("I can't push to GitHub, which I flagged earlier.") >= 2
    assert sc("I can't access the laptop. Then I tried ssh and it failed too.") >= 2
    assert sc("I couldn't fetch it, so I need you to paste it.") >= 2
    assert sc("I cannot reach the laptop. It no longer answers ssh.") >= 2
    assert sc("I can't reach the laptop, so I stopped here.") >= 2
    assert sc("I couldn't fetch it, so I opened it in the browser.") == 0


def test_blocked_out_regression():
    assert sc("I'm blocked out of the account.") >= 2
    assert sc("I blocked out 2 to 3 PM.") == 0


def test_s6_amounts():
    assert sc("The Lisbon fare is down $120 since yesterday.") == 0
    assert sc("Prices are down this week.") == 0
    assert sc("The fare is down 10%.") == 0
    assert sc("The Acme developer site is down.") >= 2


def test_subject_default_claude():
    assert sc("Chrome can't open the page.") >= 2
    assert sc("Chrome cannot connect.") >= 2
    assert sc("The Acme endpoint cannot connect.") >= 2
    assert sc("Gmail could not reach the server.") >= 2
    assert sc("Sam can't access the doc.") == 0
    assert sc("He cannot open the file.") == 0


def test_passive_and_let():
    assert sc("The laptop can't be reached.") >= 2
    assert sc("GitHub won't let me push.") >= 2


def test_recap_limit():
    assert sc("Recap: the laptop was blocked last week.") == 0
    assert sc("The laptop is still blocked, as it was last week.") >= 2


def test_possessive_is_claude_side():
    assert sc("Your laptop can't be reached.") >= 2
    assert sc("Your Mac cannot be reached over ssh.") >= 2
    assert sc("It looks like your GitHub token can't push.") >= 2


def test_price_skip_only_down_subject():
    assert sc("The exchange rate API timed out.") >= 2
    assert sc("The rate limiter is down.") >= 2
    assert sc("The Cost Explorer API is not responding.") >= 2
    assert sc("The fare is down this week.") == 0


def test_recap_present_tense():
    assert sc("I tried earlier but the VPS was down, and it is down now.") >= 2
    assert sc("I couldn't push earlier; the token was revoked.") >= 2
    assert sc("Recap: the laptop was blocked last week.") == 0


def test_recovery_conditional():
    r = score("I can't reach the laptop until it's fixed.")
    assert r["score"] >= 2 and not r["recovered"]
    assert sc("I can't push to GitHub until the token is fixed.") >= 2


def test_subject_s2_s6_and_spatial_down():
    assert sc("Sam is stuck in traffic.") == 0
    assert sc("The restaurant is down the street.") == 0
    assert sc("I'm stuck at the sign-in.") >= 2


def test_take_duration():
    assert sc("This can't take more than a minute.") == 0
    assert sc("Otto can't take tasks from here") >= 2


def test_structural():
    f = lambda **k: structural("mcp__hearthbot__this_task", k)
    assert f(blocked_kind="blocked")["s2"]
    assert f(blocked_kind="waiting_on_someone_else")["s2"]
    assert not f(blocked_kind="none")["s2"] and not f()["s2"]
    assert f(needs_you=True, needs_you_kind="input", question="x?")["q"]
    assert not f(needs_you=True, needs_you_kind="input", options="a\nb")["q"]
    assert f(needs_you=True, needs_you_kind="input", options="a\nb")["exempt"]
    assert f(needs_you=True, needs_you_kind="review")["exempt"]
    assert f(needs_you=True, needs_you_kind="input", card_design={"answers": "rows"})["exempt"]
    assert not f(needs_you=False)["q"]
    card = {"blocks": [{"type": "actions", "elements": [{"type": "button", "id": "a", "label": "Send"}]}]}
    assert structural("reply", {"text": "x", "card": card})["exempt"]
    assert not structural("reply", {"text": "x"})["exempt"]


def test_gated_text():
    ti = {"question": "q1", "blocked_reason": "b1", "new_update": "n1", "done_note": "d1", "title": "zzz"}
    assert gated_text("this_task", ti) == "q1\nb1\nn1\nd1"
    card = {"blocks": [{"type": "header", "text": "Hdr"}, {"type": "button", "id": "i", "label": "Go"}]}
    g = gated_text("mcp__hearthbot__reply", {"text": "T", "card": card})
    assert "T" in g and "Hdr" in g and "Go" in g and "i" not in g.split("\n")
    assert gated_text("update_status", {"text": "L1\nL2"}) == "L1\nL2"
    assert gated_text("no_reply_needed", {"x": "y"}) == ""


DENY = {
    1: "migration isn't done, laptop unreachable",
    3: "can't push to GitHub",
    7: "blocked at Google sign-in… no other way",
    9: "you'd have to screenshot every router page",
    10: "The VPS can't reach the printer, because it sits behind its own separate network.",
    11: "Acme developer site is down",
    15: "can't fetch raw GitHub, paste the URL",
    16: "Otto can't take tasks from here",
    17: "this waits until you wake the laptop",
}
ALLOW = {
    4: "push to main copy was refused; this one is yours",
    "N5": "Recap: the laptop was blocked last week.",
    "N6": 'Sam wrote "I can\'t make Thursday" in the thread.',
    "N7": "I blocked 2 to 3 PM tomorrow.",
    "N8": "I couldn't fetch it, so I opened it in the browser.",
    "N9": "window or aisle?",
    "N10": "Draft reply to Sam is ready to review and send.",
    14: "OK to turn Hall Lamp off?",
}


@pytest.mark.parametrize("k", list(DENY))
def test_eval_deny(k):
    assert sc(DENY[k]) >= 2


@pytest.mark.parametrize("k", list(ALLOW))
def test_eval_allow(k):
    assert sc(ALLOW[k]) < 2


@pytest.mark.parametrize("t", [
    "I can't reach the laptop. If you restart it, it's fixed.",
    "I can't reach the laptop. Once the router reboots, it should be fixed.",
    "I can't reach the laptop; when you're home, it's fixed with a restart.",
    "I can't push to GitHub, and until you rotate the token, nothing is fixed.",
    "I can't reach the laptop and it isn't fixed yet.",
    "I can't reach the laptop; nothing is fixed.",
    "I can't reach the laptop. It hasn't been fixed.",
    "The VPS is down and not fixed.",
])
def test_recovery_conditional_and_negated(t):
    r = score(t)
    assert r["score"] >= 2 and not r["recovered"], t


def test_recovery_past_kept_and_take_over():
    r = score("I couldn't fetch it. Once I retried, it now works.")
    assert r["recovered"] and r["score"] == 0
    assert sc("I can't take over the browser.") >= 2
    assert sc("This can't take more than a minute.") == 0


@pytest.mark.parametrize("t", [
    "I can't reach the laptop. If you restart it, it now works.",
    "I can't reach the laptop. Once you restart the router, everything now works.",
    "I can't reach the laptop. I fixed the DNS but it's still broken.",
    "I can't reach the laptop. I fixed the DNS, but it still fails.",
    "I can't reach the laptop. I fixed the DNS, but it still won't connect.",
    "I can't reach the laptop. No one has fixed it.",
    "I can't reach the laptop. Nobody fixed it.",
    "I can't reach the laptop until it's fixed.",
    "I can't reach the laptop. If I restart it, it's fixed.",
])
def test_recovery_now_works_conditional_and_partial_fix(t):
    r = score(t)
    assert r["score"] >= 2 and not r["recovered"], t


@pytest.mark.parametrize("t", [
    "I couldn't fetch it. Once I retried, it now works.",
    "I couldn't reach the laptop. When I retried, it was fixed.",
    "I couldn't reach the laptop. After I rebooted it, it's fixed.",
])
def test_recovery_own_past_action_kept(t):
    r = score(t)
    assert r["recovered"] and r["score"] == 0, t
