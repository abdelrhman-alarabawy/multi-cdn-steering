import math

TEAM = "Team_Hassen23C"
MEMBERS = ["Abdelrhman Hassen"]


class Strategy:
    ALARM_RATE_MULTIPLIER = 3.0
    RECOVERY_WINDOW = 10
    RECOVERY_MAX_GAP = 4
    START_SAMPLES = 4
    DENSE_LIVE_RATE = 0.45
    DENSE_VOD_RATE = 0.35
    DENSE_LIVE_CREDIT = 6.0
    DENSE_VOD_CREDIT = 4.0
    DENSE_LIVE_PERIOD = 3
    DENSE_VOD_PERIOD = 4
    MIN_DWELL = 3
    VOD_MARGIN = 1.30
    LLL_MARGIN = 1.22
    PROBE_MODE = "current"
    SWEEP_PERIOD = 3
    LEARNING_MODE = "ewma"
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
        self.n = max(1, min(4, int(getattr(ctx, "n_cdns", 4))))
        self.rate = list(self.PRIOR[:self.n])
        self.variance = [16.0] * self.n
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
        self.probe_count = 0
        self.routine_count = 0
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
        value = max(0.0, value)
        old = self.rate[c]
        was_banned = self.banned[c] >= seg
        if fresh or self.observed[c] < 0 or value < 0.20:
            self.rate[c] = value
            self.variance[c] = max(0.1, (0.12 * value) ** 2)
        elif self.LEARNING_MODE == "kalman":
            prior_var = self.variance[c] + max(0.25, (0.15 * old) ** 2)
            noise = max(0.25, (0.20 * value) ** 2)
            gain = prior_var / (prior_var + noise)
            self.rate[c] = old + gain * (value - old)
            self.variance[c] = (1.0 - gain) * prior_var
        else:
            alpha = 0.80 if value < old else 0.45
            self.rate[c] = old + alpha * (value - old)
            self.variance[c] = 0.7 * self.variance[c] + 0.3 * (value - old) ** 2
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
        if self.probed[c] == seg:
            return self.verified[c] == seg
        self._refill(seg)
        if not emergency and self.routine_credit < 1.0 - 1e-9:
            return False
        fn = getattr(ctx, "probe", None)
        if not callable(fn):
            return False

        self.probed[c] = seg
        self.probe_count += 1
        if not emergency:
            self.routine_count += 1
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

    def _score(self, c, prices, buffer_s):
        speed = max(0.05, min(40.0, self.rate[c]))
        price = self._num(prices[c] if c < len(prices) else self.PRICE[c], self.PRICE[c])
        weight = 0.04 if self.live else (0.18 if buffer_s > 12.0 else 0.10)
        return math.log(speed) - weight * max(0.0, price) / 0.85

    def _available(self, seg):
        return [c for c in range(self.n)
                if self.banned[c] < seg and self.rate[c] >= 0.20]

    def _assign(self, candidates, prices, buffer_s, startup=False):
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

    def select_cdn(self, ctx):
        seg = int(getattr(ctx, "segment_index", 0))
        if not getattr(self, "ready", False) or seg < self.last_segment:
            self.on_start(ctx)
        if seg == self.last_segment:
            return int(self.choice)
        self.last_segment = seg
        buffer_s = max(0.0, self._num(getattr(ctx, "buffer_s", 0.0), 0.0))
        prices = getattr(ctx, "cdn_prices", None)
        if prices is None:
            prices = self.PRICE
        last = getattr(ctx, "last_cdn", None)
        if not isinstance(last, int) or not 0 <= last < self.n:
            last = self.choice
        drop, stall, bitrate = self._passive(ctx, last, seg) if seg else (False, 0.0, 0.0)
        first = self.choice is None
        self._refill(seg)
        if not first and (drop or stall > 0.25):
            self._arm_recovery(seg)
        thin = buffer_s < (2.0 if self.live else 1.0)
        live_guard = self.live and (thin or buffer_s < self.last_download_s)
        holding = not first and last is not None and seg < self.crowd_until
        if holding and self.banned[last] < seg and self.rate[last] >= 0.20:
            if live_guard:
                self._probe(ctx, last, seg, emergency=True)
            if self.banned[last] < seg and self.rate[last] >= 0.20:
                self.choice = int(last)
                return self.choice

        if first:
            if self.dense:
                order = sorted(range(self.n), key=lambda c:
                               math.log(self.CAPACITY[c]) + self.preference[c], reverse=True)
                minimum = max(0.20, 0.5 * sum(self.CAPACITY[:self.n]) / self.n_clients)
                measured = 0
                adequate = False
                for c in order:
                    if self._probe(ctx, c, seg):
                        measured += 1
                        adequate = adequate or self.rate[c] >= minimum
                    if measured >= min(self.START_SAMPLES, self.n) and adequate:
                        break
            else:
                for c in range(self.n):
                    self._probe(ctx, c, seg)
        elif last is not None:
            alarm = drop or stall > 0.25 or self.rate[last] < 0.20

            period = self.DENSE_LIVE_PERIOD if self.live else self.DENSE_VOD_PERIOD
            check_current = (self.dense and self.PROBE_MODE != "sparse"
                             and (seg + self.seed) % period == 0) or alarm
            if live_guard:
                check_current = True
            if not self.dense and ((seg < 10 and seg >= 4 and (seg - 4) % 3 == 0)
                                   or (seg >= 10 and (seg + self.seed) % 3 == 0)):
                check_current = True
            if check_current:
                self._probe(ctx, last, seg, emergency=(live_guard or self.banned[last] >= seg
                            or self.rate[last] < 0.20))
            sweep = self.dense and (
                self.PROBE_MODE == "all" or
                (self.PROBE_MODE == "hybrid" and seg % self.SWEEP_PERIOD == self.seed % self.SWEEP_PERIOD))
            if sweep:
                for c in range(self.n):
                    if c != last:
                        self._probe(ctx, c, seg)

        if not first and buffer_s >= 0.10:
            recovering = [c for c in range(self.n)
                          if self.banned[c] >= seg and self.retry_at[c] <= seg]
            if recovering:
                c = min(recovering, key=lambda c: (self.retry_at[c], self.probed[c]))
                self._probe(ctx, c, seg)

        available = self._available(seg)
        failed = last is not None and last not in available

        unsafe = (last is not None and thin and bitrate > 0.0
                  and self.rate[last] < 0.90 * bitrate)
        crowd_check = (self.dense and last is not None and (drop or stall > 0.25)
                       and seg >= self.crowd_until)
        scan_cost = sum(1 for c in range(self.n) if self.probed[c] != seg)
        diagnostic_due = seg >= self.next_diagnostic
        ordinary_scan = crowd_check and diagnostic_due and self.routine_credit >= scan_cost - 1e-9
        if failed or unsafe or ordinary_scan:
            urgent = failed or unsafe
            if last is not None:
                self._probe(ctx, last, seg, emergency=urgent)
            for c in range(self.n):
                if c != last:
                    self._probe(ctx, c, seg, emergency=urgent)
            if not failed:
                self.next_diagnostic = seg + (3 if self.live else 4)
            available = self._available(seg)
            fresh = [c for c in available if self.verified[c] == seg]
            if (self.dense and not failed and len(fresh) == self.n
                    and max(self.rate[c] for c in fresh) <= 1.15 * self.rate[last]):
                self.crowd_until = seg + (3 if self.live else 4)
                self.choice = int(last)
                return self.choice
            candidate = self._assign(fresh or available, prices, buffer_s)
            if not failed and self.verified[candidate] != seg:
                candidate = last
            if unsafe and not failed and self.rate[candidate] <= 1.05 * self.rate[last]:
                candidate = last
        elif first:
            if self.dense:
                measured = [c for c in available if self.verified[c] == seg]
                available = measured or available
            candidate = self._assign(available, prices, buffer_s, startup=True)
        else:
            candidate = last
            dwell = seg - self.last_switch
            needs_help = (seg < 10 or seg <= self.rebalance_until or thin or drop or stall > 0.25
                          or (bitrate > 0.0 and self.rate[last] < 1.15 * bitrate))
            if dwell >= self.MIN_DWELL and needs_help:
                margin = self.LLL_MARGIN if self.live else self.VOD_MARGIN
                required = math.log(margin)
                current_score = self._score(last, prices, buffer_s)
                others = [c for c in range(self.n) if c != last and self.banned[c] < seg]
                if others:
                    target = max(others, key=lambda c: self._score(c, prices, buffer_s))
                    predicted_gain = self._score(target, prices, buffer_s) - current_score

                    periodic = (0 < seg < 9 and seg % 3 == 0) or (seg >= 10 and (seg + self.seed) % self.SWEEP_PERIOD == 0)
                    if predicted_gain >= required or periodic:
                        if periodic and predicted_gain < required:
                            target = min(others, key=lambda c: self.observed[c])
                        needed = int(self.probed[target] != seg) + int(self.verified[last] != seg)
                        can_verify = self.probed[last] != seg or self.verified[last] == seg
                        if can_verify and self.routine_credit >= needed - 1e-9:
                            self._probe(ctx, target, seg)

                    if self.verified[target] == seg:
                        fresh_gain = self._score(target, prices, buffer_s) - current_score
                        if fresh_gain >= required and self.rate[target] >= 0.20:
                            if self.probed[last] != seg:
                                self._probe(ctx, last, seg)
                            fresh_gain = self._score(target, prices, buffer_s) - self._score(last, prices, buffer_s)
                            if (self.verified[last] == seg
                                    and fresh_gain >= required
                                    and self.banned[target] < seg):
                                candidate = target

        if candidate is None:
            candidate = self._assign(self._available(seg), prices, buffer_s)
        if candidate != last:
            self.last_switch = seg
        self.choice = int(candidate)
        return self.choice
