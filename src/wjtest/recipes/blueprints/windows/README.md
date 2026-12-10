# The Windows family

Every Windows blueprint extends this one. It holds what they share:

- an unattended install from Microsoft's ISO (`[source] kind = "iso"`), with the virtio-win
  drivers CD attached (`[source] drivers`);
- `install/provision.ps1`: run once at the first login (OpenSSH with wjtest's key, the
  guest tools), then the machine powers off; wjtest's own setup comes over SSH afterwards;
- `install/autounattend.xml`: the answer file Windows Setup finds on the seed CD (Windows
  11's). A version whose Setup differs has its own.

## Adding a Windows version

1. **Make a layer…** on `windows` (or on the closest version), named like
   `windows-server-2028`.
2. In `blueprint.toml`: `[source] url` = its ISO, `[settings] win_image_index` = the edition
   in the ISO's `install.wim` to install (one that needs no product key), `eval_days` for an
   evaluation; `[system] firmware = "uefi"` where it doesn't need Secure Boot and a TPM.
3. `install/autounattend.xml`, when its Setup differs: the virtio driver folders (`w11`,
   `2k25`…) under `PnpCustomizationsWinPE`, the edition's questions. Values wjtest fills in:
   `@GUEST@` (the computer's name) and `@IMAGE_INDEX@` (win_image_index). On an ARM machine
   wjtest switches `amd64` to `arm64` in it, and the driver folders' `amd64` to `ARM64`.
