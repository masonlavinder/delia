#!/usr/bin/env python3
"""Record what interrupts the matrix refresh thread on its isolated core.

The bright full-row flashes mean a row was held lit too long, i.e. the refresh
thread (SCHED_FIFO 99, pinned to core 3) was paused mid-row. Nothing can
preempt that thread except the kernel itself: hard interrupts, the softirqs
that run on the way out of them, and IPIs. This turns on the kernel's own
tracepoints for exactly those on core 3 for a few seconds, WITH THE RENDERER
RUNNING AS NORMAL, and reports every interruption by name and duration.

    sudo python3 trace-core3.py            # 8 s
    SECONDS=20 sudo -E python3 trace-core3.py

Writes the report to /var/tmp/delia-core3.txt (and the raw trace beside it,
gzipped). Changes nothing permanently: tracing is switched off and its
settings restored on exit. No look at the panel is needed.

    python3 trace-core3.py --parse FILE    # re-analyse a saved raw trace
"""
import collections
import gzip
import os
import re
import sys
import time

T = "/sys/kernel/tracing"
CPU = 3
SECS = int(os.environ.get("SECONDS", "8"))
OUT = "/var/tmp/delia-core3.txt"
RAW = "/var/tmp/delia-core3.trace.gz"
EVENTS = ["irq/irq_handler_entry", "irq/irq_handler_exit",
          "irq/softirq_entry", "irq/softirq_exit",
          "ipi/ipi_entry", "ipi/ipi_exit",
          "sched/sched_switch"]
BUCKETS = [10, 25, 50, 100, 250, 1000]          # microseconds
LINE = re.compile(r"^\s*(.+?)-(\d+)\s+\[(\d+)\]\s+\S+\s+([\d.]+):\s+(\w+):\s*(.*)$")
SWITCH = re.compile(r"prev_comm=(.+?) prev_pid=(\d+) prev_prio=(\d+) prev_state=(\S+) ==> "
                    r"next_comm=(.+?) next_pid=(\d+) next_prio=(\d+)")


def rd(path):
    with open(os.path.join(T, path)) as fh:
        return fh.read().strip()


def wr(path, val):
    with open(os.path.join(T, path), "w") as fh:
        fh.write(str(val))


def capture():
    if os.geteuid() != 0:
        sys.exit("run with sudo")
    if not os.path.isdir(os.path.join(T, "events")):
        sys.exit(f"{T}/events missing — this kernel has no event tracing")
    buf = f"per_cpu/cpu{CPU}/buffer_size_kb"
    old_mask, old_buf = rd("tracing_cpumask"), rd(buf).split()[0]
    enabled = []
    try:
        wr("tracing_on", 0)
        wr("current_tracer", "nop")
        wr("tracing_cpumask", format(1 << CPU, "x"))
        wr(buf, 20480)
        wr("trace", "")
        for ev in EVENTS:
            try:
                wr(f"events/{ev}/enable", 1)
                enabled.append(ev)
            except OSError:
                pass
        print(f"tracing core {CPU} for {SECS}s ...", flush=True)
        wr("tracing_on", 1)
        time.sleep(SECS)
        wr("tracing_on", 0)
        stats = rd(f"per_cpu/cpu{CPU}/stats")
        with open(os.path.join(T, "trace")) as fh:
            text = fh.read()
    finally:
        wr("tracing_on", 0)
        for ev in enabled:
            wr(f"events/{ev}/enable", 0)
        wr("trace", "")
        wr(buf, old_buf)
        wr("tracing_cpumask", old_mask)
        wr("tracing_on", 1)
    with gzip.open(RAW, "wt") as fh:
        fh.write(text)
    os.chmod(RAW, 0o644)
    lost = re.search(r"overrun:\s*(\d+)", stats)
    head = [f"events enabled: {', '.join(e.split('/')[1] for e in enabled)}",
            f"events lost to buffer overrun: {lost.group(1) if lost else '?'}"]
    return text, head


def analyse(text, head=()):
    """-> report string. An 'interval' is one handler (or one stretch another
    task ran); overlapping/adjacent intervals merge into an 'episode', which is
    one continuous pause as the refresh thread experienced it."""
    open_irq, open_sirq, open_ipi = {}, {}, {}
    intervals = []                 # (start, end, label, hit_refresh)
    refresh_pid = None
    preempt = None                 # (ts, who) while the refresh thread is runnable but off-CPU
    first = last = None
    switches = 0

    # The refresh thread is the only prio-0 (FIFO 99) user task on this core.
    for m in SWITCH.finditer(text):
        if m.group(3) == "0" and not m.group(1).startswith("migration"):
            refresh_pid = m.group(2)
            break

    for raw in text.splitlines():
        m = LINE.match(raw)
        if not m or int(m.group(3)) != CPU:
            continue
        pid, ts, ev, rest = m.group(2), float(m.group(4)) * 1e6, m.group(5), m.group(6)
        first = ts if first is None else first
        last = ts
        on_refresh = pid == refresh_pid
        if ev == "irq_handler_entry":
            k = rest.split()[0]
            open_irq[k] = (ts, "irq " + rest.split("name=")[-1], on_refresh)
        elif ev == "irq_handler_exit":
            s = open_irq.pop(rest.split()[0], None)
            if s:
                intervals.append((s[0], ts, s[1], s[2]))
        elif ev == "softirq_entry":
            k = rest.split()[0]
            open_sirq[k] = (ts, "softirq " + rest.split("action=")[-1].rstrip("]"), on_refresh)
        elif ev == "softirq_exit":
            s = open_sirq.pop(rest.split()[0], None)
            if s:
                intervals.append((s[0], ts, s[1], s[2]))
        elif ev == "ipi_entry":
            open_ipi[rest] = (ts, "ipi " + rest.strip("()"), on_refresh)
        elif ev == "ipi_exit":
            s = open_ipi.pop(rest, None)
            if s:
                intervals.append((s[0], ts, s[1], s[2]))
        elif ev == "sched_switch":
            sm = SWITCH.search(rest)
            if not sm:
                continue
            switches += 1
            if sm.group(2) == refresh_pid and sm.group(4).startswith("R"):
                preempt = (ts, "task " + sm.group(5))        # kicked off while runnable
            elif sm.group(6) == refresh_pid and preempt:
                intervals.append((preempt[0], ts, preempt[1], True))
                preempt = None

    if first is None:
        return "no events for core %d in the trace" % CPU
    secs = (last - first) / 1e6

    per = collections.defaultdict(lambda: [0, 0.0, 0.0, 0])      # n, total, max, n on refresh
    for s, e, label, hit in intervals:
        p = per[label]
        p[0] += 1
        p[1] += e - s
        p[2] = max(p[2], e - s)
        p[3] += hit

    episodes = []                  # [start, end, {labels}] — only those that hit the refresh thread
    for s, e, label, hit in sorted(i for i in intervals if i[3]):
        if episodes and s <= episodes[-1][1] + 3:
            episodes[-1][1] = max(episodes[-1][1], e)
            episodes[-1][2].add(label)
        else:
            episodes.append([s, e, {label}])

    out = list(head)
    out.append(f"traced {secs:.1f}s on core {CPU}; refresh thread pid {refresh_pid}; "
               f"{switches} context switches ({switches / secs:.0f}/s)")
    out.append("")
    out.append("BY SOURCE (all handlers on this core)")
    out.append(f"  {'source':34s} {'count':>7s} {'/s':>7s} {'total ms':>9s} {'max us':>7s} {'hit refresh':>11s}")
    for label, (n, tot, mx, hit) in sorted(per.items(), key=lambda kv: -kv[1][2]):
        out.append(f"  {label[:34]:34s} {n:7d} {n / secs:7.1f} {tot / 1000:9.2f} {mx:7.0f} {hit:11d}")
    out.append("")
    out.append("PAUSES OF THE RUNNING REFRESH THREAD, by length")
    edges = [0] + BUCKETS + [float("inf")]
    for lo, hi in zip(edges, edges[1:]):
        n = sum(1 for s, e, _ in episodes if lo <= e - s < hi)
        name = f"{lo}-{hi} us" if hi != float("inf") else f">= {lo} us"
        out.append(f"  {name:14s} {n:7d}  {n / secs:8.2f}/s")
    out.append("")
    out.append("LONGEST 25 PAUSES")
    for s, e, labels in sorted(episodes, key=lambda x: x[0] - x[1])[:25]:
        out.append(f"  {e - s:7.0f} us  at +{(s - first) / 1e6:6.3f}s  {', '.join(sorted(labels))}")
    return "\n".join(out)


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--parse":
        opener = gzip.open if sys.argv[2].endswith(".gz") else open
        with opener(sys.argv[2], "rt") as fh:
            print(analyse(fh.read()))
        return
    text, head = capture()
    report = analyse(text, head)
    with open(OUT, "w") as fh:
        fh.write(report + "\n")
    os.chmod(OUT, 0o644)
    print(report)
    print(f"\nsaved: {OUT}  (raw: {RAW})")


if __name__ == "__main__":
    main()
