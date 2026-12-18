from datetime import datetime, time, timedelta, timezone

CHINA = timezone(timedelta(hours=8))


def instant(value):
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() is None:
        raise ValueError("快照缺少时区")
    return int(dt.timestamp())


def local(ts):
    return datetime.fromtimestamp(ts, CHINA)


def working(schedule, ts):
    now = local(ts)
    day = now.date().isoformat()
    if day in schedule["days_off"]:
        return False
    workday = now.isoweekday() in schedule["weekdays"] or day in schedule["extra_workdays"]
    return workday and time.fromisoformat(schedule["start_time"]) <= now.time() < time.fromisoformat(schedule["end_time"])


def decide(event, policy, due, preview):
    if event.human_replied is True:
        return "HUMAN_REPLIED", ""
    if event.paused:
        return "PAUSED_DRY_RUN", ""
    if not all(working(policy["work_schedule"], t) for t in (event.assigned, due, event.now)):
        return "OUT_OF_HOURS_TODO_ONLY", ""
    if event.now >= event.assigned + 600:
        return "EXPIRED_TODO_ONLY", ""
    if event.now < due:
        return "WAITING_HUMAN", ""
    if event.human_replied is not False:
        return "UNVERIFIED_TODO_ONLY", ""
    return "PREVIEW_ONLY", preview
