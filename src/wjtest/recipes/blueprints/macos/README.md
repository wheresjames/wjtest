# The macOS family

Every macOS version's blueprint extends this one. It holds what they share:

- how a macOS machine is made: Apple's restore image (`[source] kind = "ipsw"`), installed by
  Virtualization.framework, then set up unattended;
- its size (disk, memory, CPUs) and the disk space a build needs;
- `install/recovery.toml`: the steps typed in recoveryOS to turn System Integrity Protection
  off (the agent's screen and accessibility permissions need it). Test machines only.

## Adding a macOS version

1. **Make a layer…** on `macos` (or on the newest version, to start from its files), named
   like `macos-28`.
2. In `blueprint.toml`: `[source] url` = the version's restore image (`.ipsw`, from Apple's
   update servers), a `description`.
3. `install/setup.toml`: Setup Assistant's screens, answered by typing over VNC. Copy the
   newest version's and change the steps whose screens changed. Each step waits for its
   screen (`<change>`), then types; see the comments in the existing files for the tokens
   (`<click x y>`, `<s-tab>`, `<wait n>`…). Values wjtest fills in: `{user}`, `{full_name}`,
   `{password}`, and `{bootstrap}`: the command that lets wjtest in, typed in Terminal by the
   last steps.
4. Where Virtualization.framework makes the user itself (macOS 27 and newer, on a macOS 27
   Mac): `[settings] provision = "1"` and `install/provisioned.toml` (only letting wjtest in).
5. Build it (Add a machine from it). A step that goes another way stops the build with the
   screens up to there (`setup-shots/` in the image's folder): fix that step, build again.

What stays wjtest's (read-only, shown in the Files tab): `bootstrap.sh` and the relay that
let wjtest in over the VM's socket, and the setup layer (`setup/macos.sh`, `macos-tcc.sh`).
