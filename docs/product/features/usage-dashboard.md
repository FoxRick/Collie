# Usage on this device

**Status** Active

Open **Settings → Models & API keys → Usage on this device** to see message
and token totals. The panel starts collapsed. Opening it reads local totals,
Refresh reads them again, and closing it removes the report from the screen.
Hiding the panel leaves counting enabled.

The views cover the last 24 hours, seven days, eight weeks starting on Monday
and twelve calendar months, including the current partial period. Each row
shows the start of its period in local time. Repeated hours show UTC offsets.
Each view totals its own rows. Adding views together would count turns twice.

A message is one completed personal chat turn with a saved provider. Extra
model calls in that turn can add tokens without adding messages. Standalone
background jobs, separate subagent calls and temporary or shared chat routes
are outside this count. The dashboard cannot reconstruct a provider bill.
An asterisk marks partial totals and a dash means no count is available.

Earlier versions saved only daily UTC totals, which may include token
estimates. These keep their original date in daily, weekly and monthly views.
A UTC date can be one day ahead of the local calendar. In that case the
report includes an extra row where needed. The hourly view never divides
older totals across hours.

Only aggregate counts are returned. Deleting a provider removes its counts.
Clearing local data clears this history. The dashboard does not upload usage.
