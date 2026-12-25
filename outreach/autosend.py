"""Windows helpers for the dashboard: the Auto-send task and "start with Windows".

Auto-send = a Task Scheduler task that starts `outreach.send --scheduled` on weekdays, plus
AUTO_SEND=true in .env. This file never sends: send.py keeps every guard, and it also stops when
AUTO_SEND is false. Switching off writes false first, so a run that is going stops before its next
mail even if the task cannot be removed.
"""

import json
import os
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

from tzlocal import get_localzone

from outreach import settings_edit
from outreach.config import LOCAL

TASK = "InternPilot send"
ARGS = "-m outreach.send --scheduled"

XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>InternPilot Auto-send: approved mails, weekdays, with every guard of outreach.send</Description></RegistrationInfo>
  <Triggers><CalendarTrigger><StartBoundary>{start}</StartBoundary><Enabled>true</Enabled>
    <ScheduleByWeek><DaysOfWeek>{days}</DaysOfWeek><WeeksInterval>1</WeeksInterval></ScheduleByWeek>
  </CalendarTrigger></Triggers>
  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <Enabled>true</Enabled>
    <ExecutionTimeLimit>PT4H</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author"><Exec><Command>{python}</Command><Arguments>{args}</Arguments><WorkingDirectory>{root}</WorkingDirectory></Exec></Actions>
</Task>
"""

# Dates as text from PowerShell: schtasks prints them in the language of Windows.
_QUERY = ("$ErrorActionPreference='Stop'; try {{ $t = Get-ScheduledTask -TaskName '{name}' }} "
          "catch {{ 'none'; exit 0 }}; $i = $t | Get-ScheduledTaskInfo; "
          "$d = {{ param($x) if ($x -and $x.Year -gt 2000) {{ $x.ToString('yyyy-MM-dd HH:mm') }} }}; "
          "@{{ args = [string]$t.Actions[0].Arguments; state = [string]$t.State; "
          "next = [string](& $d $i.NextRunTime); last = [string](& $d $i.LastRunTime); "
          "result = $i.LastTaskResult }} | ConvertTo-Json -Compress")
RESULTS = {0: "finished", 267009: "running now", 267011: "has not run yet", 267014: "stopped by you"}


class TaskError(Exception):
    pass


def _run(args: list[str]) -> tuple[int, str]:
    r = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=30,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.returncode, (r.stdout + r.stderr).strip()


def startup_folder() -> Path:
    return Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup"


def start_at(settings, now: datetime) -> datetime:
    """The first weekday run: 9:40, or 10 minutes after the window opens if 9:40 is outside it."""
    at = now.replace(hour=9, minute=40, second=0, microsecond=0)
    lo = now.replace(hour=settings.send_start.hour, minute=settings.send_start.minute, second=0,
                     microsecond=0)
    hi = now.replace(hour=settings.send_end.hour, minute=settings.send_end.minute, second=0,
                     microsecond=0)
    if not lo <= at < hi:
        at = min(lo + timedelta(minutes=10), hi - timedelta(minutes=1))
    return at if at > now else at + timedelta(days=1)


_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def zone_note(settings, now: datetime) -> str | None:
    """Windows runs on the computer's clock: say so when the user's zone is another one."""
    mine, here = now.astimezone(LOCAL), now.astimezone(get_localzone())
    if mine.utcoffset() == here.utcoffset():
        return None
    return (f"InternPilot uses the time in {settings.time_zone} (now {mine:%H:%M}), but the clock of this "
            f"computer says {here:%H:%M}. Mails go out by the time in {settings.time_zone}.")


def task_xml(root: Path, settings, now: datetime) -> str:
    # ponytail: worked out for today. If only one of the two zones changes its clock (summer time),
    # the task starts an hour off until Auto-send is switched on again; send.py keeps the window.
    at = start_at(settings, now)
    here = at.astimezone(get_localzone()).replace(tzinfo=None)      # Windows wants its own clock
    shift = (here.date() - at.date()).days
    days = "".join(f"<{_DAYS[(i + shift) % 7]} />" for i in range(5))
    return XML.format(start=here.isoformat(), days=days, args=ARGS,
                      python=escape(str(Path(root) / ".venv" / "Scripts" / "pythonw.exe")),
                      root=escape(str(root)))


@dataclass
class Windows:
    """run and startup are replaced in tests: no test touches the real Task Scheduler."""
    root: Path
    run: Callable[[list[str]], tuple[int, str]] = lambda args: _run(args)
    startup: Path | None = None

    # -------------------------------------------------------- the task
    def status(self) -> dict:
        """{"found", "ours", "disabled", "next", "last", "result"}. ours = made by this switch,
        disabled = switched off in Windows itself."""
        code, text = self.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                               _QUERY.format(name=TASK)])
        if code != 0:
            raise TaskError("Windows Task Scheduler did not answer")
        if text == "none":
            return {"found": False, "ours": False, "disabled": False, "next": None, "last": None, "result": None}
        try:
            d = json.loads(text)
        except ValueError:
            raise TaskError("Windows Task Scheduler gave an answer I cannot read") from None
        n = d.get("result")

        def mine(t):        # the clock of Windows -> the user's zone
            try:
                at = datetime.strptime(t or "", "%Y-%m-%d %H:%M").replace(tzinfo=get_localzone())
            except ValueError:
                return None
            return f"{at.astimezone(LOCAL):%Y-%m-%d %H:%M}"
        return {"found": True, "ours": "--scheduled" in (d.get("args") or ""),
                "disabled": d.get("state") == "Disabled",
                "next": mine(d.get("next")), "last": mine(d.get("last")),
                "result": RESULTS.get(n, f"Windows code {n}")}

    def on(self, settings, now: datetime) -> None:
        """Creates the task (it replaces an older one with the same name), then AUTO_SEND=true."""
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "task.xml"
            path.write_text(task_xml(self.root, settings, now), encoding="utf-16")
            code, text = self.run(["schtasks", "/Create", "/TN", TASK, "/XML", str(path), "/F"])
        if code != 0:
            raise TaskError(f"Windows did not create the task: {text[:200]}")
        settings_edit.switch(self.root, "AUTO_SEND", True)

    def off(self) -> None:
        settings_edit.switch(self.root, "AUTO_SEND", False)      # first: stops a run that is going
        if not self.status()["found"]:
            return
        code, text = self.run(["schtasks", "/Delete", "/TN", TASK, "/F"])
        if code != 0:
            raise TaskError("Auto-send is off, so nothing will be sent, but Windows did not remove "
                            f"the task: {text[:200]}")

    # -------------------------------------------------------- start with Windows
    @property
    def _file(self) -> Path:
        return (self.startup or startup_folder()) / "InternPilot.bat"

    def starts_with_windows(self) -> bool:
        return self._file.exists()

    def set_startup(self, on: bool) -> None:
        try:
            if on:
                self._file.parent.mkdir(parents=True, exist_ok=True)
                bat = str(Path(self.root) / "start.bat").replace("%", "%%")
                # 65001 = UTF-8: a folder name with letters outside English works too
                self._file.write_text(f'@echo off\r\nchcp 65001 >nul\r\nstart "InternPilot" /min "{bat}"\r\n',
                                      encoding="utf-8", newline="")
            else:
                self._file.unlink(missing_ok=True)
        except OSError as e:
            raise TaskError(f"the Startup folder cannot be changed ({type(e).__name__})") from None
