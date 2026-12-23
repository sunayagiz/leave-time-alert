# leave-time-alert

Tells you when to leave for an appointment by public transport in Germany, with live delays and cancellations.
The messages are in Turkish:

> 🚆 10 dakika içinde evden çık. Diş hekimi 15:00, Hauptstr. 5, 12345 Musterstadt.
> 14:12 S 6 (yön: Nordstadt Hbf), durak: Musterplatz, peron 2, 2 dk gecikmeli.
> 14:31 RE 5, durak: Musterstadt Hbf, peron 4.
> 1 aktarma, varış 14:48. Durağa 7 dk yürüyüş hesapta.

If a vehicle is cancelled after the alert, or a delay breaks a change, one more message gives the new way.

## Use
It is a library. Your program brings the calendar and sends the messages; call `tick()` once a minute.

```python
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from leave_time_alert.rules import HomeStop
from leave_time_alert.transitous import Transitous
from leave_time_alert.watch import LeaveWatcher

service = Transitous(contact="https://example.org/your-project")
stop_id, full_name = service.find_stop("Musterplatz, Musterstadt")
home = HomeStop(stop_id, full_name, walk=timedelta(minutes=7))
watcher = LeaveWatcher(your_calendar, service, print, home, ZoneInfo("Europe/Berlin"), Path("leave_alerts.json"))
```

`your_calendar(first_day, last_day)` returns a list of `leave_time_alert.rules.Event`.
If you run a changed copy, put your own web address into `contact`.

## Data and privacy
Journeys come from [Transitous](https://transitous.org/), a free service run by volunteers.
Its data sources and their licences: **https://transitous.org/sources/**. Addresses and walks use data
© [OpenStreetMap](https://www.openstreetmap.org/copyright) contributors.
Transitous allows open-source, non-commercial use only; see its [conditions](https://transitous.org/api/).

Sent to Transitous: the home stop, the position or the street and town of the appointment, and the time.
Never sent: title, notes, guests, home address. Keep httpx's request log off, because these values stand in the
request address: `logging.getLogger("httpx").setLevel(logging.WARNING)`.

## Tests
`pip install -e .[test]`, then `pytest`. No test uses the network.

## Licence
MIT, because Transitous asks for a published open-source licence and MIT is one, the same that MOTIS itself uses.
