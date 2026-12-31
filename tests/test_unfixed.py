"""H9u: a closing message that leaves a problem unfixed is held once. Run: python3 tests/test_unfixed.py"""
import json, os, sys, tempfile, time, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import gate as G
import lexicon as X

# A turn that should be held: nothing failed, nothing was called blocked.
LEFT = ("All three changes are now on GitHub.\n\n**The importer's date bug is not fixed by anything so far.** "
        "The run stopped twice.\n\n**Next:** I'm holding the second batch of changes until the import finishes.")
CLEAN = "The fix is pushed (commit abc1234). 12 tests pass and the app is restarted on this build."


class Unfixed(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.now = time.time()

    def stop(self, **payload):
        return G.decide("Stop", payload, self.now, self.d)

    def test_a_message_that_leaves_a_problem_is_held_and_says_why(self):
        self.assertEqual(X.unfixed(LEFT), ["U1", "U4"])
        out = self.stop(last_assistant_message=LEFT)
        self.assertEqual(out["decision"], "block")
        self.assertIn("not fixed, waiting or holding", out["reason"])
        with open(os.path.join(self.d, "gate.jsonl")) as f:
            line = [json.loads(l) for l in f][-1]
        self.assertEqual((line["hook"], line["verdict"], line["kind"], line["n"]), ("H9u", "hold", "U1+U4", 2))
        self.assertNotIn("importer", json.dumps(line), "the log holds tags, never message text")

    def test_a_finished_turn_ends(self):
        self.assertEqual(X.unfixed(CLEAN), [])
        self.assertIsNone(self.stop(last_assistant_message=CLEAN))

    def test_it_holds_once_per_turn(self):
        self.assertIsNone(self.stop(last_assistant_message=LEFT, stop_hook_active=True))

    def test_each_family(self):
        for fam, text in {"U1": "That bug isn't fixed.", "U2": "The export still fails on large files.",
                          "U3": "I'll fix that later.", "U4": "I'll wait for the job to end.",
                          "U5": "I couldn't finish the migration.", "U6": "The change is untested."}.items():
            self.assertEqual(X.unfixed(text), [fam], text)

    def test_code_and_quotes_are_not_the_writers_prose(self):
        self.assertEqual(X.unfixed("Renamed the flag.\n```\n# not fixed yet\n```\n> it is still broken\nDone, with `not fixed` removed."), [])

    def test_phrases_named_in_double_quotes_are_not_reports(self):
        self.assertEqual(X.unfixed('It holds a message that says "not fixed", "still failing" or \u201cI\u2019m holding\u201d.'), [])
        self.assertEqual(X.unfixed('He said "ship it". The export is still broken.'), ["U2"])

    def test_the_closing_message_is_read_from_the_transcript(self):
        path = os.path.join(self.d, "t.jsonl")
        rows = [{"type": "assistant", "message": {"content": [{"type": "text", "text": "Old turn: still broken."}]}},
                {"type": "user", "message": {"content": "next"}},
                {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash"}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}},
                {"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": "not fixed"}]}},
                {"type": "assistant", "message": {"content": [{"type": "text", "text": CLEAN}]}}]
        with open(path, "w") as f:
            f.write("\n".join(json.dumps(r) for r in rows) + "\n")
        self.assertIsNone(self.stop(transcript_path=path), "an earlier turn and a subagent's words do not count")
        with open(path, "a") as f:
            f.write(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "It is not fixed."}]}}) + "\n")
        self.assertEqual(self.stop(transcript_path=path)["decision"], "block")

    def test_off_and_the_config_switch(self):
        import ledger as L
        L.write_mode(self.d, "off")
        self.assertIsNone(self.stop(last_assistant_message=LEFT))
        L.write_mode(self.d, "shadow")
        self.assertEqual(self.stop(last_assistant_message=LEFT)["decision"], "block", "live in shadow too")

    def test_the_shipped_mode_is_on(self):
        import ledger as L
        self.assertEqual(L.read_mode(tempfile.mkdtemp()), "on")


if __name__ == "__main__":
    unittest.main()
