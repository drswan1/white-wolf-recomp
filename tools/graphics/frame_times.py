"""How fast was a run of the port, and was the graphics chip the limit? From a recording of Mullion's profiler (port/build.py run --profile), however long.
frame_times.py [FOLDER] [SECONDS]    a line for every SECONDS of the run (default 10)

"busy": so long the graphics chip worked for each frame. "idle": so long it had nothing to do. About 1 ms idle: the chip is the limit. Much more: the
program is, or the frame limit in the game's menu. What the chip spends its time on: gpu_time.py."""
import bisect, glob, os, statistics, sys

FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "work", "M1", "profile")


def read(folder):
    """when the program handed over each frame, and (from, to) for each piece of the graphics chip's work, in ns. Only these lines: a recording has 2 MB
    for each second"""
    frames, work = [], []
    with open(glob.glob(os.path.join(folder, "*.diag"))[0]) as f:
        for line in f:
            if line.startswith(("frame\t", "cmdbuf\t")) and line.endswith("\n"):
                kind, _, _, *times = line.split("\t")
                if kind == "frame":
                    frames.append(int(times[0]))
                else:
                    work.append((int(times[2]), int(times[3])))
    return sorted(frames), sorted(work)


def clock(work):
    """a function: so long the chip had worked until a time. Pieces of work may overlap"""
    begins, ends, before, total = [], [], [], 0
    for begin, end in work:
        begin = max(begin, ends[-1]) if ends else begin
        if end > begin:
            begins.append(begin)
            ends.append(end)
            before.append(total)
            total += end - begin

    def worked(time):
        i = bisect.bisect_right(begins, time) - 1
        return before[i] + min(time, ends[i]) - begins[i] if i >= 0 else 0
    return worked


def stretches(folder, seconds):
    """[{start: seconds from the first frame, frames, per_second, the others: milliseconds of a frame}]. slowest: 99 % are faster"""
    frames, work = read(folder)
    worked, rows, first = clock(work), [], 0
    while first < len(frames) - 1:
        last = max(bisect.bisect_right(frames, frames[first] + seconds * 1e9) - 1, first + 1)
        times = sorted((b - a) / 1e6 for a, b in zip(frames[first:last], frames[first + 1:last + 1]))
        n, length = last - first, (frames[last] - frames[first]) / 1e6
        busy = (worked(frames[last]) - worked(frames[first])) / 1e6
        rows.append(dict(start=(frames[first] - frames[0]) / 1e9, frames=n, per_second=1000 * n / length, median=statistics.median(times),
                         slowest=times[int(n * .99)], busy=busy / n, idle=(length - busy) / n))
        first = last
    return rows


def show(folder=FOLDER, seconds=10):
    print("from second   frames per second   median   slowest 1%   chip busy   idle (ms for each frame)")
    for row in stretches(folder, seconds):
        print("%(start)11.0f %(per_second)19.1f %(median)8.1f %(slowest)12.1f %(busy)11.1f %(idle)6.1f" % row)


if __name__ == "__main__":
    show(*sys.argv[1:2], *map(float, sys.argv[2:3]))
