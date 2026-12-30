# Call of Duty 2 Fast Download Setup (Windows + IIS)

## 1. Prepare files

Place downloadable files in the same relative structure as the game
server, e.g.:

``` text
D:\CoD2serv\
└── main\
    └── mp_cerje.iwd
```

## 2. Install and configure IIS

In **Turn Windows features on or off**, enable: - Internet Information
Services - World Wide Web Services → Common HTTP Features → Static
Content - IIS Management Console

In IIS Manager, right-click **Default Web Site** → **Add Virtual
Directory**: - **Alias:** `CoD2serv` - **Physical path:** `D:\CoD2serv`

IIS serves this folder at `http://192.168.88.98/CoD2serv/` (assuming the
PC's LAN IP is `192.168.88.98` and the site uses port 80).

## 3. Set folder permissions

On `D:\CoD2serv` → **Properties → Security → Edit → Add**, add
`IIS_IUSRS` and allow: - Read & execute - List folder contents - Read

Apply to subfolders and files.

## 4. Add the IWD MIME type

In IIS Manager, select the `CoD2serv` virtual directory → **MIME Types →
Add**: - **File name extension:** `.iwd` - **MIME type:**
`application/octet-stream`

## 5. Allow HTTP through Windows Firewall

Run PowerShell **as Administrator**:

``` powershell
New-NetFirewallRule -DisplayName "COD2 HTTP Downloads" -Direction Inbound -Protocol TCP -LocalPort 80 -Action Allow
```

Also allow the COD2 game port separately if needed (example: UDP 28960).

## 6. Configure the COD2 server CFG

``` cfg
set sv_allowDownload "1"
set sv_wwwDownload "1"
set sv_wwwBaseURL "http://192.168.88.98/CoD2serv"
set sv_wwwDlDisconnected "0"
```

Do **not** add a trailing slash to `sv_wwwBaseURL`. HTTP downloads use
TCP port 80; the game server can continue using UDP port 28960.

## 7. Test

Open this URL from a browser on the server PC or another LAN PC:

`http://192.168.88.98/CoD2serv/main/mp_cerje.iwd`

The file should download. Also test a known text file,
e.g. `http://192.168.88.98/CoD2serv/localization.txt`.

If a file returns 404, verify the IIS virtual-directory path and that
the file exists at the matching location. If IIS reports 404.3, check
the `.iwd` MIME type. If access is denied, check folder permissions. If
other LAN PCs cannot connect, check Windows Firewall and network access.

## 8. Players outside your LAN

`192.168.88.98` is a private LAN address and is not reachable directly
from the internet. External players need a public IP address or domain,
router port forwarding for **TCP 80** to the server PC, and an
appropriate public URL in `sv_wwwBaseURL`. Keep the COD2 game port
forwarding separate (typically UDP 28960).
