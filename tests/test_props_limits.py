"""Properties of the usage limits: a full or cooling account never looks free, and a free one is found."""

from datetime import datetime
import unittest
from unittest.mock import patch

from helpers import TempHome
from prop import prop
from cli_subagents import accounts, claude_usage, limits, usage_view
from cli_subagents.config import Account, load_config
from cli_subagents.fsutil import write_json

NOW = 1_800_000_000.0
HOUR, DAY = 3600, 86400
UNITS = {"s": 1, "sec": 1, "seconds": 1, "m": 60, "min": 60, "minutes": 60, "h": HOUR, "hr": HOUR, "hours": HOUR,
         "d": DAY, "day": DAY, "days": DAY}
UNREADABLE = ("2 weeks", "1 month", "3 mo", "1 year", "5:34 PM", "2030-01-02", "500ms")


class StatedResetProperties(unittest.TestCase):
    """5b53546, ACCT-25, X-2, L1, L2: a limit message's own time was cut short or misread."""

    @prop(cases=300)
    def test_a_cooldown_lasts_as_long_as_the_message_says(self, g):
        amounts = [(g.integer(1, 40), g.choice(list(UNITS))) for _ in range(g.integer(1, 3))]
        gap = g.choice(("", " "))
        stated = g.choice((" ", ", ", " and ")).join(f"{count}{gap}{unit}" for count, unit in amounts)
        lead = g.choice(("Retry-After: ", "retry after ", "Quota will reset in ", "Resets in "))
        seconds = sum(count * UNITS[unit] for count, unit in amounts)
        text = f"{g.word()} limit. {lead}{stated}{g.choice(('', '.', ' (request 12)'))}"
        end = accounts.cooldown_end(text, NOW + 1, 60, now=NOW)
        self.assertEqual(end - NOW, min(seconds, accounts.MAX_COOLDOWN_SECONDS), text)

    @prop(cases=60)
    def test_a_time_it_cannot_read_falls_back_instead_of_reading_as_seconds(self, g):
        text = g.choice(("Retry-After: ", "retry after ", "resets in ")) + g.choice(UNREADABLE)
        reset = g.choice((None, NOW + g.integer(1, 6 * DAY)))
        self.assertEqual(accounts.cooldown_end(text, reset, 60, now=NOW), reset or NOW + HOUR, text)

    @prop(cases=150)
    def test_a_clock_time_is_its_next_occurrence(self, g):
        now = datetime(2030, 1, g.integer(1, 20), g.integer(0, 23), g.integer(0, 59), 30)
        at = now.replace(hour=g.integer(0, 23), minute=g.integer(0, 59), second=0)
        shown = at.strftime("%I:%M %p") if g.boolean() else at.strftime("%H:%M")
        end = accounts.stated_reset(g.choice(("try again at ", "resets at ")) + shown, now.timestamp())
        found = datetime.fromtimestamp(end)
        self.assertEqual((found.hour, found.minute), (at.hour, at.minute))
        self.assertTrue(-60 <= (found - now).total_seconds() <= DAY, (now, shown, found))


def opens_at(until, probe):
    return min(until, probe) if probe is not None else until


class StoreHome(TempHome):
    def setUp(self):
        super().setUp()
        self.now = NOW
        self.enterContext(patch.object(accounts.time, "time", lambda: self.now))

    def reset_store(self, runtime="claude", records=None):
        path = accounts._usage_path(runtime)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, records or {})


class CooldownProperties(StoreHome):
    """ACCT-18, 5b53546: overlapping limit answers opened an account early."""

    @prop(cases=30)
    def test_another_limit_answer_never_opens_an_account_earlier(self, g):
        self.now = NOW
        self.reset_store()
        pool = g.choice((None, "big"))
        until = opens = 0.0
        for _ in range(g.integer(2, 5)):
            self.now += g.integer(1, 3 * HOUR)
            # What the runner stores: it may try again after an hour, unless the reset is exact.
            new_until = self.now + g.choice((1, 60, HOUR, 5 * HOUR, 2 * DAY, 7 * DAY))
            probe = self.now + HOUR if new_until > self.now + HOUR and g.boolean(0.7) else None
            governs = until > self.now
            opens = max(opens if governs else 0, opens_at(new_until, probe))
            until = max(until, new_until) if governs else new_until
            if pool:
                accounts.set_pool_cooldown("claude", "a1", pool, new_until, "limited", probe)
            else:
                accounts.set_cooldown("claude", "a1", new_until, "limited", probe)
            record = accounts.load_usage("claude")["a1"]
            entry = record["pools"][pool] if pool else record
            self.assertEqual(entry["cooldown_until"], until)
            for moment in (self.now, opens - 1):
                self.assertEqual(accounts.cooldown_until(entry, moment), until, (moment - self.now, entry))
            self.assertIsNone(accounts.cooldown_until(entry, opens))


class UsageStoreProperties(StoreHome):
    """ACCT-7, ACCT-17, ACCT-20, ACCT-31, X-1, L5, 27e0960: a stored figure was erased, replaced by an
    older one, or changed by merely reading it."""

    @prop(cases=50)
    def test_the_newest_figure_of_each_window_stays(self, g):
        self.now = NOW
        legacy = g.boolean(0.3)
        expected = {"seven_day": 0.5} if legacy else {}
        # A record from before observations were stamped, read or not before the first new event.
        self.reset_store(records={"a1": {"updated": NOW - 60, "windows": {
            "seven_day": {"utilization": 0.5, "resets_at": NOW + 9 * DAY}}}} if legacy else None)
        newest = 0.0
        for _ in range(g.integer(1, 6)):
            self.now += g.integer(2, 600)
            action = g.choice(("event", "event", "observation", "lease", "read", "no figure"))
            if action == "observation" and legacy and not newest:
                continue  # an unstamped record cannot say which of the two is older
            figures = {name: g.integer(0, 100) / 100
                       for name in g.sample(["five_hour", "seven_day"]) or ["five_hour"]}
            if action == "event":
                accounts.record_rate_limit_event("claude", "a1", {"unifiedWindows": {
                    name: {"utilization": used, "resetsAt": NOW + 9 * DAY} for name, used in figures.items()}})
                expected |= figures
                newest = self.now
            elif action == "observation":
                observed = self.now - g.integer(1, 900)
                accounts.update_usage("claude", "a1", observed_at=observed, windows={
                    name: {"utilization": used, "resets_at": NOW + 9 * DAY} for name, used in figures.items()})
                if observed >= newest:
                    expected |= figures
                    newest = observed
            elif action == "lease":
                accounts.update_usage("claude", "a1", last_used=self.now)
            elif action == "read":
                accounts.load_usage("claude")
            else:  # Claude Code leaves `utilization` out of some events
                accounts.record_rate_limit_event("claude", "a1", {
                    "status": "allowed", "rateLimitType": g.choice(("five_hour", "seven_day")),
                    "resetsAt": NOW + 9 * DAY, "utilization": g.choice((None, "n/a", float("nan")))})
            stored = accounts._read_usage("claude").get("a1") or {}
            self.assertEqual({name: window["utilization"] for name, window in (stored.get("windows") or {}).items()},
                             expected, action)
            if newest:
                self.assertEqual(stored["observed_at"], newest, action)

    @prop(cases=10)
    def test_an_event_without_a_figure_leaves_a_full_account_full(self, g):
        self.now = NOW
        self.reset_store()
        used = g.number(0.95, 1)
        accounts.record_rate_limit_event("claude", "a1", {
            "rateLimitType": "seven_day", "utilization": used, "resetsAt": NOW + DAY})
        self.now += g.integer(1, HOUR)
        accounts.record_rate_limit_event("claude", "a1", {
            "status": "allowed", "rateLimitType": "seven_day", "resetsAt": NOW + DAY})
        self.assertEqual(limits.utilization(accounts.load_usage("claude")["a1"], self.now), used)


class AdmissionProperties(StoreHome):
    """ACCT-9, ACCT-10, ACCT-24, CORE-8, aa9ecb2: a start was refused with a free account around, or let
    onto a full one, and the runner leased an account admission had held back."""

    def setUp(self):
        super().setUp()
        self.write_config(accounts=("a1", "a2", "a3", "a4"))
        self.config = load_config()
        self.runtime = self.config.runtime("claude")
        self.runtime.include_primary = False
        self.enterContext(patch.object(limits, "_alternatives", return_value=[]))
        self.enterContext(patch.object(usage_view, "room_line", return_value=""))

    def seats(self, g):
        """Seats in random states, their stored records, and the names that can take a job now."""

        seats, records, usable = [], {}, []
        for index in range(g.integer(1, 4)):
            name = f"a{index + 1}"
            seat = Account(name, self.root / "homes" / name, fallback=g.boolean(0.3))
            state = g.choice(("free", "free", "full", "reset", "cooling", "probe", "unknown"))
            used = g.integer(95, 100) / 100 if state != "free" else g.integer(0, 94) / 100
            record = {"observed_at": NOW - 60, "updated": NOW - 50, "windows": {
                "five_hour": {"utilization": 0.1, "resets_at": NOW + HOUR},
                "seven_day": {"utilization": used, "resets_at": NOW + (-60 if state == "reset" else DAY)}}}
            if state in ("cooling", "probe"):
                record |= {"cooldown_until": NOW + DAY, "cooldown_probe_at": NOW + (HOUR if state == "cooling" else -60)}
            if state != "unknown":
                records[name] = record
            if state not in ("full", "cooling"):
                known = {"free": max(0.1, used), "reset": 0.1}.get(state, 0.0)
                usable.append((seat.fallback, known, name))
            seats.append(seat)
        return seats, records, usable

    @prop(cases=60)
    def test_admission_and_the_lease_find_a_free_account_and_never_a_full_one(self, g):
        self.runtime.accounts, records, usable = self.seats(g)
        self.runtime.when_full = g.choice(("refuse", "queue"))
        self.reset_store(records=records)
        continuation = g.choice((None, "an-earlier-job"))
        try:
            chosen = limits.admit(self.config, "claude", now=NOW, continuation=continuation).account
            self.assertIsNotNone(chosen, "no slot is busy, so there is nothing to wait for")
        except limits.LimitError:
            chosen = None
        lease, _ends, _busy = accounts.acquire(self.runtime)
        leased = lease.account.name if lease else None
        if lease:
            lease.release()
        best = {name for fallback, known, name in usable if (fallback, known) == min(usable)[:2]}
        for picked in (chosen, leased):
            self.assertIn(picked, best or {None})
        # Naming the account gives the same answer, however the job would wait for a slot.
        pinned = g.choice(self.runtime.accounts).name
        try:
            limits.admit(self.config, "claude", now=NOW, account=pinned, continuation=continuation)
            allowed = True
        except limits.LimitError:
            allowed = False
        self.assertEqual(allowed, pinned in {name for _, _, name in usable})

    @prop(cases=20)
    def test_admission_knows_every_seats_own_usage_reading(self, g):
        """The `/usage` reading of a seat other than the primary never reached admission."""

        self.runtime.accounts = [Account(f"a{n + 1}", self.root / "homes" / f"a{n + 1}") for n in range(g.integer(1, 4))]
        names = [account.name for account in self.runtime.accounts]
        self.reset_store(records={name: {"observed_at": NOW - DAY, "updated": NOW - DAY, "windows": {
            "seven_day": {"utilization": 0.1, "resets_at": NOW + DAY}}} for name in names if g.boolean()})
        readings = {name: g.choice((0, 0.4, 0.94, 0.95, 0.99, 1)) for name in [*names, "primary"]}
        failed = set(g.sample([*names, "primary"])) if g.boolean(0.2) else set()

        def observation(_config, *, account=None, **_kwargs):
            name = account.name if account else "primary"
            if name in failed:
                return {}
            return {"observed_at": NOW - 5, "checked_at": NOW - 5, "groups": {}, "windows": {
                "seven_day": {"utilization": readings[name], "resets_at": NOW + DAY}}}

        with (patch.object(usage_view, "refresh_claude", self._real_refresh_claude),
              patch.object(claude_usage, "observation", observation)):
            for name in g.shuffled([*names, "primary"]):
                if name in failed:
                    continue
                try:
                    limits.admit(self.config, "claude", now=NOW, account=name)
                    allowed = True
                except limits.LimitError:
                    allowed = False
                self.assertEqual(allowed, readings[name] < 0.95, name)
        stored = accounts.load_usage("claude")
        for name in {*names, "primary"} - failed:
            self.assertEqual(stored[name]["windows"]["seven_day"]["utilization"], readings[name], name)


if __name__ == "__main__":
    unittest.main()
