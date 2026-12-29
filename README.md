# Cerje LAN app

Runs the CoD2 tournament: registration, teams, schedule, connect commands, results, team standings and player statistics.

## Start

1. Install 64-bit Python 3.11 or newer on the host PC. Select "Add python.exe to PATH".
2. Double-click `start.bat`. The first start needs internet to install a few packages; later starts do not.
3. If Windows Firewall asks, allow access on **private** networks.
4. The admin page opens. Choose the admin password. This is only possible on the host PC.
5. Players open the address shown in the black window, for example `http://192.168.1.10:8080`.

Keep the black window open during the party.

## Run the tournament

1. **Teams:** add teams and assign players. Set skill ratings on the Players page.
2. **Schedule:** generate it, then change maps or pairs if you want.
3. **Live:** open stage 1. With RCON the app sets up each server. Otherwise enter the two commands shown in that server's window and select "Server is ready". Players see their connect command.
4. Results are saved at the end of each map, or enter them by hand. Then open the next stage.

## Data

Everything is in the `data` folder. A backup is saved in `data\backups` after every stage. Copy that folder to another PC now and then.

To restore a backup, stop the app, delete `cerje.db`, `cerje.db-wal` and `cerje.db-shm` from `data`, copy the backup there and rename it to `cerje.db`.

**Forgotten admin password:** stop the app and run this in the app folder, then choose a new one on the host PC:

    .venv\Scripts\python.exe -c "import sqlite3; c=sqlite3.connect('data/cerje.db'); c.execute('DELETE FROM setting WHERE name=\'admin_hash\''); c.commit()"

## Automatic results and statistics

Do this once for each server on the **Servers** page, then select **Test**:

1. **Log file:** the full path of that server's log, for example `D:\CoD2\main\games_mp_1.log`. Each server needs its own file: start it with `+set g_log games_mp_1.log`. Also set `g_logSync 1`, so lines are written at once.
2. **RCON password:** letters and digits only. It lets the app set the match password and map, and recognise players by PC address.

Without RCON everything still works, but you set up servers by hand and link each game to a player once on the **Players** page.

- The app only counts what happens after a match is marked ready, and skips anything already in the log.
- When the map ends, the result is saved by itself. If the app cannot tell the teams apart, the Live page says what to do.
- If log reading fails, enter the result by hand, or use **More actions > Import** with the log file.
- The database and its backups contain the RCON password, so do not share them.

## Go back to version 1

1. Stop the app.
2. Rename the folders `app` and `data`, for example to `app_v2` and `data_v2`.
3. Extract `CerjeLAN_v1_backup.zip` into this folder and replace files when asked.
4. Start `start.bat`.

This also restores the data from the moment of the backup (Dec 29, before version 2).
