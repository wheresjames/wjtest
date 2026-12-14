# Running a Mac as a test node

A Mac shared as a node (`sudo wjtest node install`, see [macOS](macos.md#a-mac-as-a-shared-node))
runs macOS VMs, Linux and Windows VMs and Linux containers for everyone who uses it. macOS
VMs are the demanding part: Apple's Virtualization framework runs them only inside a
logged-in desktop session, and it needs that session's user to have their keys unlocked.
This page covers setting a node Mac up so that holds, checking that it does, and what to do
when it doesn't.

```
  boot ──► automatic login (user wjtest) ──► keybag unlocked ──► wjtestd in gui/<uid>
                                                   │                    │
                         screen lock ──► keybag locked             macOS VMs start,
                                         VMs fail to start/save    save and restore
```

## What the node needs

- **Apple silicon and macOS 14 or later.** Saved states, which let a lease restore a running
  macOS VM in seconds instead of booting it, need macOS 14.
- **FileVault off.** Automatic login needs it, and the node user has to be logged in for its
  VMs to run.
- **Disk space.** About 80 GB free to build a macOS machine (the restore image alone is about
  17 GB), and about 3 GB for each saved state.
- **The Command Line Tools** (`xcode-select --install`), for the `wjtest-vz` helper.
- **wjtest installed where the node user can read it.** `node install` runs the daemon with
  the Python it was started with, and checks that the `wjtest` user can import wjtest from
  there.
  For [updates from another computer](sharing.md#updating-a-node), the node user must also
  be able to write there. Either install wjtest somewhere that user owns, or use a checkout
  shared through a group the node user belongs to (writable by the group).
  A Homebrew install (`brew install wheresjames/tap/wjtest`) is readable by every user, and
  `node install` names it through `$(brew --prefix)/opt/wjtest`, so `brew upgrade wjtest`
  keeps the node's agents working. It isn't updated from another computer: run
  `brew upgrade wjtest` on the Mac, then restart the node's wjtestd
  (`sudo launchctl kickstart -k gui/$(id -u wjtest)/com.wjtest.wjtestd`, or restart the Mac).
  When the application firewall is on and the upgrade brought a new Python, wjtestd's log says
  so: run `sudo wjtest node install` again to let the new one through.

## How the node runs

`node install` creates a `wjtest` user and makes it log in automatically at boot. wjtestd and
Colima run as launchd agents in that user's desktop session (the `gui/<uid>` domain). That's
what macOS VMs need: a process started from SSH, or from a launchd daemon, can't run them.

- **Restart the daemon inside the session.** Use `launchctl kickstart -k gui/<uid>/com.wjtest.wjtestd`,
  or restart the Mac. Don't start wjtestd by hand over SSH. The same goes for running a
  command in the session over SSH: `launchctl asuser` gives the command the session's launchd
  domain but not its security session, and keys and keychains go by the security session. A
  dependable way to run something truly inside the session is a one-shot LaunchAgent,
  loaded with `sudo launchctl bootstrap gui/<uid> <plist>`.
- **Check that the daemon is in the right session.** `sudo launchctl procinfo <pid>` shows its
  `session id` and domain. They should match the console's, which
  `ioreg -n Root -d1 -a` lists under `IOConsoleUsers` (`kSCSecuritySessionID`).

## The node user's keybag

This is the part that matters most.

macOS keeps each user's data-protection keys in a **keybag**, which the Secure Enclave
unlocks with the user's login password. Logging in, automatic login included, unlocks it.
Locking the screen locks it again, at once, when the keybag grace period is 0, which it is
by default. While a user's keybag is locked, the Secure Enclave refuses to create or use keys
for that user.

Virtualization needs those keys for every macOS VM:

- **Starting one** signs with the VM host's identity key. With the keybag locked, the VM
  fails to start with `VZErrorDomain Code=1 "The virtual machine failed to start"`.
- **Saving its state** (`saveMachineStateTo`, what wjtest's saved states use) creates a new
  key in the system keychain. With the keybag locked, Apple's VM process crashes, and the
  save fails with `Internal Virtualization error. The virtual machine stopped
  unexpectedly`.

The system log says the real reason, from `com.apple.Virtualization.VirtualMachine`:

```
SecKeyCreateRandomKey_ios failed: ... errSecInteractionNotAllowed ...
  <sepk:* kid=...>: unable to generate key, AKSError=-536870174
SecKeyCreateSignature failed: ... -25308 "<sepk:p256(u) ...>: unable to sign digest"
```

`AKSError=-536870174` (`0xe00002e2`) is the keystore saying "not permitted". Unlocking the
login keychain (`security unlock-keychain`) doesn't help: these keys don't live there.

### The account's password and its keybag must stay in step

The keybag has its own copy of the user's password, and **some ways of changing a password
change the account's but not the keybag's**:

| How the password is changed | Account | Keybag |
|---|---|---|
| `sysadminctl -oldPassword <old> -newPassword <new>`, run as the user | changed | changed |
| `node install --password` (wjtest uses the line above) | changed | changed |
| `dscl . -passwd /Users/<user> <old> <new>` | changed | **left on the old one** |
| An admin's reset (`sysadminctl -adminUser … -resetPasswordFor`) | changed | **not fixed** |
| Re-setting the same password as the user, once it's out of step | unchanged | **not fixed** |

Once they're out of step, automatic login still works, because it checks the account's
password. The screen unlocks too. But the keybag never unlocks again. Nothing looks wrong
until macOS VMs fail, and it can stay hidden for days: a keybag unlocked at an earlier
boot stays unlocked until the next restart, so VMs keep working until the Mac restarts.

**Never change the node user's password with `dscl`.** Change it with `node install
--password`, or with `sysadminctl -oldPassword … -newPassword …` run as the user.

### Checking that the keybag unlocks

After every restart, look at what loginwindow logged for the node user's login:

```sh
/usr/bin/log show --last 10m --style compact \
  --predicate 'process == "loginwindow" AND eventMessage CONTAINS "messagetraceKeybagUnlockResult"' \
  | grep -A1 Calling | grep UnlockSuccess
```

`UnlockSuccess = YES` is right. `NO` at every login means the keybag is out of step with the
password. To see the history, use `--last 7d`: the first `NO` is when it went wrong.

### When the keybag is out of step

Only the password the keybag still has can bring it back. If that's lost (the usual case:
it's a password that was replaced), **make the node account again**.
The node's data survives it:

1. Turn automatic login off and restart, so the node user isn't logged in:
   `sudo defaults delete /Library/Preferences/com.apple.loginwindow autoLoginUser`,
   `sudo rm /etc/kcpassword`, `sudo shutdown -r now`.
2. Move the home aside and delete the user (a user with a secure token needs an admin's
   credentials): `sudo mv /Users/wjtest /Users/wjtest.old`, then
   `sudo sysadminctl -deleteUser wjtest -adminUser <admin> -adminPassword -`.
3. Install the node again with a password that is kept: `sudo wjtest node install --password -`.
4. Move the node's state back, and give it to the new user (it usually gets the same uid):
   `~/.local/share/wjtest` (images, layers, the node's identity and enrollment),
   `~/.config/wjtest/machines`, and `~/.colima` and `~/.docker` for its containers. Leave the
   old `Library` behind: the new user starts with a fresh login keychain.
5. Restart. The new user's first login makes its keybag with the new password: check for
   `UnlockSuccess = YES`, then lease a macOS VM.
6. Turn the screen lock off in the new session (next section).

The node's enrollment, its machines and its images are all in what moves back, so the
computers that use the node don't notice.

## Screen lock off

With the screen lock on, the node's display sleeping locks the screen, and with it the
keybag. Leases then can't save or restore, and after a restart can't even start VMs, until
someone unlocks it.

Turn it off **inside the node user's session**: macOS refuses the change from anywhere else.
`node install` tries, and warns when macOS refuses. Either:

- in the session (at the Mac, or over Screen Sharing): System Settings › Lock Screen ›
  "Require password after screen saver begins or display is turned off" › **Never**; or
- run `sysadminctl -screenLock off -password <the user's password>` from a one-shot
  LaunchAgent in `gui/<uid>` (see [How the node runs](#how-the-node-runs)). `sysadminctl
  -screenLock status` should then say `screenLock is off`.

**Checking it:** `ioreg -n Root -d1 -a` lists the console session under `IOConsoleUsers`. It
has `"CGSSessionScreenIsLocked": true` while the screen is locked; when it's unlocked, the
key isn't there. `wjtest doctor`, run as the node user, says the same. While the screen is
locked, macOS leases boot instead of restoring or saving, and say why in their log.

The display sleeping is what usually locks it, so `node install` also sets `pmset displaysleep 0`
(and no system or disk sleep), and wjtestd holds `caffeinate -d` while it runs. That keeps
the display awake even when the setting above couldn't be changed, but not after someone
locks the screen by hand.

A restart while the screen is locked brings it back locked: loginwindow locks the screen
right after automatic login if it was locked at shutdown.

## Saved states

```
  first lease of a layer:   boot (~1-2 min) ──► desktop up ──► save state (~3 GB)
  every lease after:        restore (~15 s) ──► desktop already up
```

A macOS lease from a layer that has a saved state restores it, instead of booting, in about
15 seconds, with the desktop already up. The first lease that boots from a layer saves one
once its desktop is up (a few seconds, about 3 GB), so later leases restore it. There's a
saved state for each of the two MAC addresses macOS VMs take turns using, so two leases can
run at once.

- **When saving fails,** wjtest marks the layer in `warm/unsavable.json`, in the image's
  directory, and its leases boot from then on. The mark holds until the `wjtest-vz` helper
  changes, and isn't written while the screen is locked. Once the cause is fixed, delete the
  mark to try again:
  `find -L ~/.local/share/wjtest/images -name unsavable.json -delete`, as the node user.
  The `-L` matters: images are reached through a `current` symlink, which `find` doesn't
  follow by default.
- `WJTEST_VZ_WARM=0` turns saved states off; every lease boots.
- A save failure reports Virtualization's underlying errors, though for keystore failures
  there usually aren't any. The system log has the cause.

## After a restart

Check, in this order:

1. The node user is the console user: `ioreg -n Root -d1 -a`, `kCGSSessionUserNameKey`.
2. Its keybag unlocked: `UnlockSuccess = YES` (see above).
3. Its screen isn't locked: no `CGSSessionScreenIsLocked`.
4. wjtestd runs in that session: `pgrep -u wjtest -f "daemon run"`, and
   `launchctl procinfo` if in doubt.
5. A macOS lease starts.

## Reading the system log

- **Run `log` by its full path, `/usr/bin/log`.** In zsh, macOS's default shell, plain `log`
  is a shell builtin, and `log show …` fails with "too many arguments".
- An admin user can read the whole log without sudo.
- Much of it is redacted as `<private>`. Error codes and the security framework's messages
  usually aren't.
- Useful predicates:
  - `process BEGINSWITH "com.apple.Virtualization"`: Apple's VM processes;
  - `process == "wjtest-vz"`: wjtest's helper;
  - `process == "loginwindow"`: logins, screen locks and keybag unlocks;
  - `process == "ReportCrash"`: crashes, such as an assertion in Virtualization's VM process.
- Entries at the debug level don't stay long. Look straight after reproducing a failure.

## Root over SSH

- Without a terminal, sudo's authorization doesn't carry from one `sudo` to the next, even
  within one SSH command. Run everything that needs root in one `sudo -S sh -c '…'`.
- Keep passwords out of command lines and logs. `sysadminctl … -adminPassword -` and
  `node install --password -` read them from the terminal or stdin.

## Symptoms and causes

| Symptom | Likely cause | Fix |
|---|---|---|
| macOS lease: `The virtual machine failed to start` (`VZErrorDomain 1`), log: `SecKeyCreateSignature failed … AKSError=-536870174` | the node user's keybag is locked: screen locked, or out of step with the password since a restart | unlock the session; if `UnlockSuccess = NO` at every login, [make the account again](#when-the-keybag-is-out-of-step) |
| Saving fails: `Internal Virtualization error. The virtual machine stopped unexpectedly`, log: `SecKeyCreateRandomKey_ios failed … errSecInteractionNotAllowed` | the same | the same |
| `macOS machines run in a desktop session` | started from SSH or a daemon, not from wjtestd in the node user's session | lease through wjtestd; restart it in the session |
| Leases always boot, never restore | the layer is marked unsavable, the screen is locked, or `WJTEST_VZ_WARM=0` | fix the cause, then delete `unsavable.json` |
| Everything worked, then stopped after a restart | the keybag was unlocked only by an earlier boot's login | check `UnlockSuccess` |
