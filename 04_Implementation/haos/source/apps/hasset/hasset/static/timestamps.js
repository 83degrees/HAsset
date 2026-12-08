(() => {
  let date, relative;
  try {
    date = new Intl.DateTimeFormat(undefined, {
      year: "numeric", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZoneName: "short"
    });
    relative = new Intl.RelativeTimeFormat(undefined, {numeric: "auto"});
  } catch {
    return;
  }
  for (const element of document.querySelectorAll("time[data-local-time][datetime]")) {
    const moment = new Date(element.dateTime);
    if (Number.isNaN(moment.getTime())) continue;
    element.textContent = date.format(moment);
    if (!element.hasAttribute("data-relative-time")) continue;
    const delta = (moment.getTime() - Date.now()) / 1000;
    const [unit, interval] = Math.abs(delta) < 3600 ? ["minute", 60]
      : Math.abs(delta) < 86400 ? ["hour", 3600] : ["day", 86400];
    const age = document.createElement("span");
    age.className = "time-age";
    age.textContent = " (" + relative.format(Math.round(delta / interval), unit) + ")";
    element.after(age);
  }
})();
