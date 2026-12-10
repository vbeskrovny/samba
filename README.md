# Samba server

Source: https://github.com/vbeskrovny/samba

Our own Alpine-based Samba image, plus a web GUI in a second container
that manages users, groups, shares, folders and server settings. Changes
apply within seconds, without a restart.

- **GUI:** `http://<server>:8445` (plain HTTP, meant for the local network)
- **Login:** GUI admins log in with their Samba name and password. Mark
  users as GUI admin on the **Users** page. Until the first one is marked
  there, the users in `GUI_ADMINS` (`docker-compose.yml`) may log in.

## Screenshots

| | |
|---|---|
| <a href="https://raw.githubusercontent.com/vbeskrovny/samba/main/screenshots/01-login.png"><img src="https://raw.githubusercontent.com/vbeskrovny/samba/main/screenshots/01-login.png" alt="Login" width="400"></a><br>Login | <a href="https://raw.githubusercontent.com/vbeskrovny/samba/main/screenshots/02-users.png"><img src="https://raw.githubusercontent.com/vbeskrovny/samba/main/screenshots/02-users.png" alt="Users" width="400"></a><br>Users |
| <a href="https://raw.githubusercontent.com/vbeskrovny/samba/main/screenshots/03-groups.png"><img src="https://raw.githubusercontent.com/vbeskrovny/samba/main/screenshots/03-groups.png" alt="Groups" width="400"></a><br>Groups | <a href="https://raw.githubusercontent.com/vbeskrovny/samba/main/screenshots/04-shares.png"><img src="https://raw.githubusercontent.com/vbeskrovny/samba/main/screenshots/04-shares.png" alt="Shares" width="400"></a><br>Shares |
| <a href="https://raw.githubusercontent.com/vbeskrovny/samba/main/screenshots/05-share-form.png"><img src="https://raw.githubusercontent.com/vbeskrovny/samba/main/screenshots/05-share-form.png" alt="Share form" width="400"></a><br>Share form | <a href="https://raw.githubusercontent.com/vbeskrovny/samba/main/screenshots/06-browse.png"><img src="https://raw.githubusercontent.com/vbeskrovny/samba/main/screenshots/06-browse.png" alt="Folder browser" width="400"></a><br>Folder browser |
| <a href="https://raw.githubusercontent.com/vbeskrovny/samba/main/screenshots/07-connections.png"><img src="https://raw.githubusercontent.com/vbeskrovny/samba/main/screenshots/07-connections.png" alt="Connections" width="400"></a><br>Connections | <a href="https://raw.githubusercontent.com/vbeskrovny/samba/main/screenshots/08-settings.png"><img src="https://raw.githubusercontent.com/vbeskrovny/samba/main/screenshots/08-settings.png" alt="Settings" width="400"></a><br>Settings |

## In the GUI

| Page | What you can do |
|---|---|
| Users | Add, rename and delete users, change passwords, make GUI admins |
| Groups | Groups of users, which can be given access to shares; rename them |
| Shares | Shares and their access, recycle bin, emptying the bin |
| Connections | Who is connected and which files are open (safe to restart?) |
| Settings | Workgroup, server description |

A share can use **any folder in the samba container**, open to everyone
or to selected users. The host folders are mounted under `/mnt`.
**Browse**, next to a folder field, lists folders starting at `/mnt` and
can go up to `/`. It creates new folders only inside `/mnt`, because
anywhere else they would be lost when the container is recreated, and
not directly in `/mnt` or `/mnt/usb`, because those hold the drives
themselves. Folders whose names use other characters than letters,
digits, spaces and `. _ -` are shown greyed out: they can't be shared.

Samba works as `smbuser`, so outside `/mnt/usb` the normal file
permissions apply: Samba's own password files can't be read through a
share. Shares under `/mnt/usb` work as root (see below). A share there
open to everyone lets anyone on the network read, change and delete
everything on that drive without a password.

## First start

```
cp docker-compose.example.yml docker-compose.yml   # then adjust the mounts
docker compose up -d
```

`docker-compose.yml` is this machine's deployment and stays out of git.

### With the Docker Hub images

Prebuilt images for amd64 and arm64 are on Docker Hub as
`vbeskrovny/samba` and `vbeskrovny/samba-gui`. Without cloning the
repository, put this into an empty folder as `docker-compose.yml`:

```yaml
services:
  samba:
    image: vbeskrovny/samba
    container_name: samba
    # Samba ties its identity (SID) to the hostname, so keep it fixed.
    hostname: samba
    restart: unless-stopped
    ports:
      - "445:445"
      - "139:139"
    volumes:
      # Host folders to share, mounted under /mnt.
      - ./data:/mnt/data
      - ./samba-users:/data/users:ro
      - ./samba-status:/data/status
      - ./samba-private:/var/lib/samba/private

  samba-gui:
    image: vbeskrovny/samba-gui
    restart: unless-stopped
    environment:
      # Who may log in to the GUI until GUI admins are set on its Users page.
      GUI_ADMINS: admin
    ports:
      - "8445:8445"
    volumes:
      - ./samba-users:/data/users
      - ./samba-status:/data/status:ro
    read_only: true
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
```

Then create the first user, `admin`, and start:

```
read -rs -p "Password: " PASS; echo
printf '%s\n' "$PASS" | docker compose run --rm -T samba-gui python3 -m app.cli add admin
docker compose up -d
```

Log in to the GUI as `admin` with that password.

## Layout

```
docker-compose.example.yml  # example for docker-compose.yml (not in git)
Dockerfile                  # targets: samba, gui, test
app/                        # GUI, command line and sync process (Python)
tests/                      # unit and integration tests
screenshots/                # pictures of the GUI for this README
manage-samba-users.sh       # manage users from the command line
samba-users/smbusers        # users with hashed passwords (smbpasswd format)
samba-users/shares.json     # shares, groups and settings
samba-status/               # result of the last sync, shown in the GUI
samba-private/              # Samba's own state (accounts, server identity)
```

## Folders on the host

Host folders, such as USB drives, are mounted under `/mnt` in
`docker-compose.yml`. Example:

```yaml
services:
  samba:
    volumes:
      - ./public:/mnt/public
      - type: bind
        source: /mnt/usb
        target: /mnt/usb
        bind:
          propagation: rslave
```

Here `/mnt/usb` is the host's own `/mnt/usb`, where `/etc/fstab` mounts
each USB drive by UUID. A new drive needs its own fstab entry.

The empty folder underneath each drive is locked with `chattr +i`. While a
drive is unplugged, nothing can be written there, so files can't end up on
the system disk by mistake. For a new drive, create and lock its folder
before mounting it for the first time:

```
mkdir /mnt/usb/<NAME> && chattr +i /mnt/usb/<NAME>
```

## Shares

Global create/directory masks are `666`/`777`. Shares under `/mnt/usb`
run as `force user = root` instead: drives formatted FAT/exFAT/NTFS have
no real per-file Unix permissions, so masks mean nothing there. Access is
still limited by the share's user list, but those users effectively get
root-level file access on that share.

Each share has a **recycle bin**, which you can switch off in the share
form. With the bin on, deleting a file over SMB moves it into a hidden
`.deleted/` folder inside that share instead of erasing it. Folders are
kept, and a file with the same name gets a new name instead of being
overwritten. To recover a file, open the share's `.deleted/` folder.

- **Empty bin** on the Shares page deletes everything in the bin.
- **Empty automatically after N days** in the share form (0 = never).
  The samba container checks every 6 hours. A file's age counts from
  when the check first found it in the bin, because Samba keeps the
  file's own dates. Files already in the bin therefore get the full
  period.
- Switching the bin off makes deletes permanent from the next
  connection on. An existing `.deleted/` folder stays until you empty it.

## Windows 11 clients can't connect to guest shares without a password

Windows 10/11 disables "insecure guest logons" by default, so the
Windows SMB client refuses to even attempt a password-free connection
to shares open to everyone, regardless of the server's
`guest ok = yes` - this is a client-side policy, not a server
misconfiguration.

Fix on the Windows machine (one-time, requires admin):

- In an elevated PowerShell/Command Prompt:
  ```
  reg add "HKLM\SYSTEM\CurrentControlSet\Services\LanmanWorkstation\Parameters" /v AllowInsecureGuestAuth /t REG_DWORD /d 1 /f
  ```
  then reboot.
- Or via Group Policy (Pro/Enterprise only): `gpedit.msc` ->
  Computer Configuration -> Administrative Templates -> Network ->
  Lanman Workstation -> **Enable insecure guest logons** -> Enabled.

## Managing users

Use the GUI, or the command line:

```
./manage-samba-users.sh add <username>      # prompts for a password
./manage-samba-users.sh passwd <username>
./manage-samba-users.sh del <username>
./manage-samba-users.sh list
```

Renaming a user keeps their password, shares, groups and admin rights;
they log in again with the new name. Renaming a group updates every share
that uses it. Deleting a user, renaming them or changing their password
ends their connections. A
deleted user is also removed from every share. A share with no users
left is switched off, not opened.

Locked out of the GUI? Reset an admin's password with `passwd` above.

## Groups

Create groups in the GUI and give them access to shares. If someone has
access in more than one way, the higher level counts. Groups are stored in
`samba-users/shares.json`; they are not Unix groups.

## Managing shares

Add and edit shares in the GUI. The folder must exist: create it with
Browse first. Deleting a share never deletes files.

A host folder that isn't mounted yet needs a mount in
`docker-compose.yml` (see above), then `docker compose up -d`.
If it is a Linux folder, make it writable for Samba once:
`./manage-samba-users.sh share-init /srv/music` (not for FAT/exFAT/NTFS
drives). This changes the folder's owner and mode.

## How changes are applied

The GUI only writes the files in `samba-users/`. It has no Docker access
and can't see the shared files. For folder lists, new folders and
connections it asks the samba container through a small request file. `app/sync.py` runs in the samba
container, checks those files every 2 seconds, validates them, generates
`smb.conf` and reloads Samba. If a file is invalid, the last working
state stays active and the GUI shows the error.

## Updates and maintenance

Samba security fixes arrive only when the image is rebuilt:

```
docker compose build --pull --no-cache && docker compose up -d
```

```
docker compose logs -f samba      # logs
docker build --target test -t samba-test . && docker run --rm --init samba-test   # tests
```
