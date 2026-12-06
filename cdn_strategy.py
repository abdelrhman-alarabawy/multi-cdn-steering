"""Multi-CDN player. Read select_cdn first: one viewer, one decision per segment.

The course runner provides ctx (measurements, buffer, viewer ID and prices).
ctx.probe(cdn) returns an estimated speed in Mbps. The runner accounts for the
20 ms delay of each distinct check. This file decides which CDN to use.
"""
import math

TEAM = "Team_Hassen23C"
MEMBERS = ["Abdelrhman Hassen"]


class Strategy:
    def select_cdn(self, ctx):
        """Choose one CDN for this viewer's next segment."""
        if self._repeat_request(ctx):
            return self.choice

        if self.choice is None:
            choice = self._choose_starting_route(ctx)       # A. Join
        else:
            self._learn_from_last_download(ctx)             # B. Learn
            choice = self._protect_playback(ctx)            # C. Handle trouble
            if choice is None:
                choice = self._compare_for_normal_playback(ctx)  # D. Stay or switch

        return self._remember_choice(choice)

    def _repeat_request(self, ctx):
        """Start a new session if needed, or reuse a completed decision."""
        segment = int(getattr(ctx, "segment_index", 0))
        if not getattr(self, "ready", False) or segment < self.last_segment:
            self.on_start(ctx)
        if segment == self.last_segment:
            return True

        self.last_segment = segment
        self.buffer = max(0.0, self._num(getattr(ctx, "buffer_s", 0.0), 0.0))
        self.prices = getattr(ctx, "cdn_prices", None)
        if self.prices is None:
            self.prices = self.PRICE
        self.current = getattr(ctx, "last_cdn", None)
        if not isinstance(self.current, int) or not 0 <= self.current < self.n:
            self.current = self.choice
        return False

    def _choose_starting_route(self, ctx):
        # A runner resuming partway through playback can supply download history.
        self._learn_from_last_download(ctx)
        self._probe_startup(ctx, self.last_segment)
        urgent = self._check_for_trouble(ctx)
        if urgent is not None:
            return urgent
        available = self._available(self.last_segment)
        if self.dense:
            measured = [c for c in available if self.verified[c] == self.last_segment]
            available = measured or available
        return self._assign(available, self.prices, self.buffer, startup=True)

    def _learn_from_last_download(self, ctx):
        segment = self.last_segment
        drop, stall, self.bitrate = False, 0.0, 0.0
        if segment:
            drop, stall, self.bitrate = self._passive(ctx, self.current, segment)
        self._refill(segment)
        self.alarm = drop or stall > 0.25
        if self.choice is not None and self.alarm:
            self._arm_recovery(segment)
        self.low_buffer = self.buffer < (2.0 if self.live else 1.0)

    def _protect_playback(self, ctx):
        segment = self.last_segment
        live_guard = self.live and (self.low_buffer or self.buffer < self.last_download_s)
        if self._hold_during_crowd(ctx, self.current, segment, live_guard):
            return self.current
        self._monitor_current(ctx, self.current, segment, live_guard, self.alarm)
        self._check_recovery(ctx, segment)
        return self._check_for_trouble(ctx)

    def _check_for_trouble(self, ctx):
        current = self.current
        if current is None:
            return None
        segment = self.last_segment
        failed = current not in self._available(segment)
        unsafe = self.low_buffer and self.bitrate > 0 and self.rate[current] < 0.90 * self.bitrate
        if failed or unsafe or self._crowd_scan_due(current, segment, self.alarm):
            return self._scan_alternatives(ctx, current, segment, failed, unsafe)
        return None

    def _remember_choice(self, choice):
        if choice != self.current:
            self.last_switch = self.last_segment
        self.choice = int(choice)
        return self.choice

    def _score(self, c, prices, buffer_s):
        """Our ranking for CDN c. prices are dollars per GB; buffer_s is seconds of video."""
        speed = max(0.05, min(40.0, self.rate[c]))  # Estimated Mbps, limited for scoring.
        fallback = self.PRICE[c]
        price = self._num(prices[c], fallback) if c < len(prices) else fallback
        weight = 0.10  # Movie with 12 seconds of buffer or less.
        if self.live:
            weight = 0.04
        elif buffer_s > 12.0:
            weight = 0.18
        return math.log(speed) - weight * max(0.0, price) / 0.85

    def _probe_startup(self, ctx, seg):
        routes = range(self.n)
        if self.dense:
            # Viewer preferences stagger the order; retain it even when probes fail.
            routes = sorted(routes, key=lambda c: math.log(self.CAPACITY[c]) + self.preference[c], reverse=True)
        for c in routes:
            self._probe(ctx, c, seg)

    def _hold_during_crowd(self, ctx, current, seg, live_guard):
        if current is None or seg >= self.crowd_until or current not in self._available(seg):
            return False
        if live_guard:
            self._probe(ctx, current, seg, emergency=True)
        return current in self._available(seg)

    def _monitor_current(self, ctx, current, seg, live_guard, alarm):
        if current is None:
            return
        if self.dense:
            period = self.DENSE_LIVE_PERIOD if self.live else self.DENSE_VOD_PERIOD
            scheduled = (seg + self.seed) % period == 0
        elif seg < 10:
            scheduled = seg >= 4 and (seg - 4) % 3 == 0
        else:
            scheduled = (seg + self.seed) % 3 == 0
        if scheduled or alarm or live_guard or self.rate[current] < 0.20:
            emergency = live_guard or self.banned[current] >= seg or self.rate[current] < 0.20
            self._probe(ctx, current, seg, emergency=emergency)

    def _check_recovery(self, ctx, seg):
        if self.buffer >= 0.10:
            due = [c for c in range(self.n) if self.banned[c] >= seg and self.retry_at[c] <= seg]
            if due:
                target = min(due, key=lambda c: (self.retry_at[c], self.probed[c]))
                self._probe(ctx, target, seg)

    def _crowd_scan_due(self, current, seg, alarm):
        if not self.dense or current is None or not alarm:
            return False
        cost = sum(self.probed[c] != seg for c in range(self.n))
        return seg >= max(self.crowd_until, self.next_diagnostic) and self.routine_credit >= cost - 1e-9

    def _scan_alternatives(self, ctx, current, seg, failed, unsafe):
        urgent = failed or unsafe
        self._probe(ctx, current, seg, emergency=urgent)
        for c in range(self.n):
            if c != current:
                self._probe(ctx, c, seg, emergency=urgent)
        if not failed:
            self.next_diagnostic = seg + (3 if self.live else 4)
        available = self._available(seg)
        fresh = [c for c in available if self.verified[c] == seg]
        if self.dense and not failed and len(fresh) == self.n:
            if max(self.rate[c] for c in fresh) <= 1.15 * self.rate[current]:
                self.crowd_until = seg + (3 if self.live else 4)
                return current
        rival = self._assign(fresh or available, self.prices, self.buffer)
        if not failed and self.verified[rival] != seg:
            return current
        if unsafe and not failed and self.rate[rival] <= 1.05 * self.rate[current]:
            return current
        return rival

    def _compare_for_normal_playback(self, ctx):
        current, seg = self.current, self.last_segment
        low_buffer, alarm, bitrate = self.low_buffer, self.alarm, self.bitrate
        needs_help = (seg < 10 or seg <= self.rebalance_until or low_buffer or alarm
                      or (bitrate > 0 and self.rate[current] < 1.15 * bitrate))
        if seg - self.last_switch < self.MIN_DWELL or not needs_help:
            return current
        others = [c for c in range(self.n) if c != current and self.banned[c] < seg]
        if not others:
            return current

        def score(c):
            return self._score(c, self.prices, self.buffer)

        rival = max(others, key=score)
        margin = math.log(self.LLL_MARGIN if self.live else self.VOD_MARGIN)
        previous = score(current)
        gain = score(rival) - previous
        periodic = (0 < seg < 9 and seg % 3 == 0) or (seg >= 10 and (seg + self.seed) % self.SWEEP_PERIOD == 0)
        if gain >= margin or periodic:
            if periodic and gain < margin:
                rival = min(others, key=lambda c: self.observed[c])
            needed = int(self.probed[rival] != seg) + int(self.verified[current] != seg)
            can_verify = self.probed[current] != seg or self.verified[current] == seg
            if can_verify and self.routine_credit >= needed - 1e-9:
                self._probe(ctx, rival, seg)
        if self.verified[rival] != seg or self.rate[rival] < 0.20 or score(rival) - previous < margin:
            return current
        self._probe(ctx, current, seg)  # Reuses a reading from this segment if already probed.
        if self.verified[current] == seg and score(rival) - score(current) >= margin and self.banned[rival] < seg:
            return rival
        return current

    ALARM_RATE_MULTIPLIER = 3.0
    RECOVERY_WINDOW = 10
    RECOVERY_MAX_GAP = 4
    DENSE_LIVE_RATE = 0.45
    DENSE_VOD_RATE = 0.35
    DENSE_LIVE_CREDIT = 6.0
    DENSE_VOD_CREDIT = 4.0
    DENSE_LIVE_PERIOD = 3
    DENSE_VOD_PERIOD = 4
    MIN_DWELL = 3
    VOD_MARGIN = 1.30
    LLL_MARGIN = 1.22
    SWEEP_PERIOD = 3
    START_FLOOR = 0.90
    PRICE = (0.85, 0.80, 0.60, 0.40)
    PRIOR = (24.0, 23.0, 20.0, 16.0)
    CAPACITY = (400.0, 380.0, 300.0, 225.0)

    @staticmethod
    def _get(obj, names, default=None):
        for name in names:
            value = obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)
            if value is not None:
                return value
        return default

    @staticmethod
    def _num(value, default=None):
        try:
            value = float(value)
            return value if math.isfinite(value) else default
        except (TypeError, ValueError, OverflowError):
            return default

    @staticmethod
    def _mix(value):
        value = (value ^ (value >> 16)) * 0x7FEB352D & 0xFFFFFFFF
        value = (value ^ (value >> 15)) * 0x846CA68B & 0xFFFFFFFF
        return value ^ (value >> 16)

    def on_start(self, ctx):
        """Start this viewer's own history. ctx.client_id is assigned by the runner."""
        self.n = max(1, min(4, int(getattr(ctx, "n_cdns", 4))))
        self.rate = list(self.PRIOR[:self.n])
        self.observed = [-100] * self.n
        self.probed = [-100] * self.n
        self.verified = [-100] * self.n
        self.banned = [-1] * self.n
        self.choice = None
        self.crowd_until = -1
        self.rebalance_until = -1
        self.retry_at = [-1] * self.n
        self.retry_gap = [2] * self.n
        self.next_diagnostic = -1
        self.last_download_s = 0.0
        self.last_segment = -1
        self.last_switch = -100
        self.live = str(getattr(ctx, "client_type", "vod")).lower() == "lll"

        n_clients = self._num(getattr(ctx, "n_clients", 10), 10.0)
        self.n_clients = max(1.0, n_clients)
        self.dense = n_clients >= 64
        if self.dense:
            self.routine_rate = self.DENSE_LIVE_RATE if self.live else self.DENSE_VOD_RATE
            self.routine_credit = self.DENSE_LIVE_CREDIT if self.live else self.DENSE_VOD_CREDIT
        else:
            self.routine_rate = 0.9 if self.live else 0.7
            self.routine_credit = 12.0 if self.live else 10.0
        self.credit_segment = max(0, int(getattr(ctx, "segment_index", 0)))
        h = 2166136261
        for byte in str(getattr(ctx, "client_id", 0)).encode("utf-8", "replace"):
            h = ((h ^ byte) * 16777619) & 0xFFFFFFFF
        self.seed = self._mix(h)

        self.preference = []
        for c in range(self.n):
            u = (self._mix(self.seed ^ ((c + 1) * 0x9E3779B9)) + 0.5) / 4294967296.0
            self.preference.append(-math.log(-math.log(u)))
        if not self.dense:
            cid = self._num(getattr(ctx, "client_id", 0), 0.0)
            self.pref_cdn = int((cid % n_clients) * self.n / n_clients)
        else:
            self.pref_cdn = None
        self.ready = True

    def _update(self, c, value, seg, fresh=False):
        """Store Mbps for CDN c. Fresh probes replace the estimate; downloads smooth it."""
        value = max(0.0, value)
        old = self.rate[c]
        was_banned = self.banned[c] >= seg
        if fresh or self.observed[c] < 0 or value < 0.20:
            self.rate[c] = value
        else:
            alpha = 0.80 if value < old else 0.45
            self.rate[c] = old + alpha * (value - old)
        self.observed[c] = seg
        if value < 0.20:
            if not was_banned:
                self._arm_recovery(seg)
                self.retry_gap[c] = 2
            elif fresh:
                self.retry_gap[c] = min(self.RECOVERY_MAX_GAP, 2 * self.retry_gap[c])
            if fresh or not was_banned:
                self.retry_at[c] = seg + self.retry_gap[c]
            self.banned[c] = float("inf")
        elif fresh:
            if was_banned:
                self._arm_recovery(seg)
            self.retry_at[c] = -1
            self.retry_gap[c] = 2
            self.banned[c] = -1

    def _arm_recovery(self, seg):
        self._refill(seg)
        self.rebalance_until = max(self.rebalance_until, seg + self.RECOVERY_WINDOW)

    def _refill(self, seg):
        elapsed = max(0, seg - self.credit_segment)
        boosted = max(0, min(seg, self.rebalance_until) - self.credit_segment)
        ceiling = max(4.0, self.routine_credit)
        earned = self.routine_rate * (elapsed + (self.ALARM_RATE_MULTIPLIER - 1.0) * boosted)
        self.routine_credit = min(ceiling, self.routine_credit + earned)
        self.credit_segment = max(self.credit_segment, seg)

    def _probe(self, ctx, c, seg, emergency=False):
        """Ask the platform once per CDN per segment. Emergency skips our credit check."""
        if self.probed[c] == seg:
            return self.verified[c] == seg
        self._refill(seg)
        if not emergency and self.routine_credit < 1.0 - 1e-9:
            return False
        fn = getattr(ctx, "probe", None)
        if not callable(fn):
            return False

        self.probed[c] = seg
        if not emergency:
            self.routine_credit = max(0.0, self.routine_credit - 1.0)
        try:
            result = fn(c)
        except Exception:
            return False
        value = self._num(self._get(result, (
            "estimated_throughput_mbps", "throughput_mbps")))
        if value is None:
            value = self._num(result)
        if value is None or value < 0.0:
            return False
        self._update(c, value, seg, fresh=True)
        self.verified[c] = seg
        return True

    def _passive(self, ctx, last, seg):
        """Read the last download. Return a speed-drop flag, seconds stalled and video Mbps."""
        history = getattr(ctx, "history", None)
        recent = history[-1] if history else None
        value = self._num(self._get(recent, (
            "throughput_mbps",)))
        if value is None:
            value = self._num(self._get(ctx, ("ewma_throughput_mbps",)))
        stall = self._num(self._get(recent, (
            "stall_s",)), 0.0)
        bitrate = self._num(self._get(recent, ("bitrate_mbps",)), 0.0)
        size = max(0.0, self._num(self._get(recent, ("size_mb",)), 0.0))
        latency = max(0.0, self._num(self._get(recent, ("ttfb_ms",)), 0.0)) / 1000.0
        self.last_download_s = 8.0 * size / value + latency if value is not None and value > 0.0 else 0.0
        drop = False
        if last is not None and value is not None and value >= 0.0:
            drop = value < 0.50 * self.rate[last]
            self._update(last, value, seg)
        return drop, stall, bitrate

    def _available(self, seg):
        return [c for c in range(self.n)
                if self.banned[c] < seg and self.rate[c] >= 0.20]

    def _assign(self, candidates, prices, buffer_s, startup=False):
        """Shortlist nearly equal routes by speed and price, then use viewer preference."""
        if not candidates:
            return max(range(self.n), key=lambda c: (
                self.rate[c], -self.probed[c], -self.banned[c], -c))
        scores = [(self._score(c, prices, buffer_s), c) for c in candidates]
        top = max(s for s, c in scores)
        floor = self.START_FLOOR if startup and self.dense else 0.90
        good = [c for s, c in scores if s >= top + math.log(floor)]

        def pref_key(c):
            pref = self.preference[c] + (1.20 if startup and getattr(self, "pref_cdn", None) == c else 0.0)
            return 2.0 * self._score(c, prices, buffer_s) + pref
        return max(good, key=pref_key)
