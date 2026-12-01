"""`csa follow --view`: a viewer relay mirrors a job and takes nothing from the manager. Fake CLIs only."""

import io
import re

from test_watch_peek import JobFiles, claude_text, claude_tool
from cli_subagents import jobs, messages, watch as watch_module
from cli_subagents.follow import follow


class ViewModeTests(JobFiles):
    def view(self, job, start=None):
        out = io.StringIO()
        follow(job, start=start, max_wait=1, out=out, window=1, view=True)
        return out.getvalue()

    def test_a_viewer_never_takes_questions_notes_or_the_result_from_the_manager(self):
        job = self.make_job(events=[claude_text("working on it"), claude_tool("t1", "Bash", {"command": "ls"})])
        question = messages.post_from_worker(job, "Which port?", kind="question")
        text = self.view(job)
        self.assertIn("STILL RUNNING", text.splitlines()[-1])
        self.assertIn("Which port?", text)
        self.assertIn("--view", text)
        self.assertTrue(messages.has_new_for_host(job))
        self.assertNotIn(question["id"], messages.followed(job))
        # A manager's watch still stops on the question.
        out = io.StringIO()
        watch_module.watch(job, every=0, out=out)
        self.assertIn("[csa] QUESTION", out.getvalue())
        self.finish(job, "the full result text")
        ending = text
        for _ in range(5):  # the relay's loop: continue at the offset csa printed
            offset = int(re.search(r"--from (\d+)", ending).group(1))
            ending = self.view(job, start=offset)
            if "STILL RUNNING" not in ending.splitlines()[-1]:
                break
        self.assertIn("[csa] DONE", ending.splitlines()[-1])
        self.assertNotIn("the full result text", ending)
        self.assertTrue(jobs.claim_delivery(job))  # still unclaimed: the manager collects it
