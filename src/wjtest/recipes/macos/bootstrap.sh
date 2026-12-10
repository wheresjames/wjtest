#!/bin/sh
# What wjtest needs to reach a new macOS guest, run as root by Setup Assistant's last step
# (the macOS blueprint's install/setup.toml types it in, gzipped and base64-encoded): tester's
# passwordless sudo, the vsock relay (vsock-relay.pl: the only way in),
# Remote Login and wjtest's SSH key. Everything else is setup/macos.sh, over SSH.
set -e
echo '{user} ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/wjtest
chmod 440 /etc/sudoers.d/wjtest
mkdir -p /usr/local/libexec
echo '{relay_b64}' | base64 -D > /usr/local/libexec/wjtest-vsock
cat > /Library/LaunchDaemons/com.wjtest.vsock.plist <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>com.wjtest.vsock</string>
<key>ProgramArguments</key><array><string>/usr/bin/perl</string><string>/usr/local/libexec/wjtest-vsock</string></array>
<key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
</dict></plist>
PLIST
launchctl bootstrap system /Library/LaunchDaemons/com.wjtest.vsock.plist
launchctl enable system/com.openssh.sshd
launchctl bootstrap system /System/Library/LaunchDaemons/ssh.plist 2>/dev/null || true
home=$(dscl . -read /Users/{user} NFSHomeDirectory | awk '{print $2}')
mkdir -p "$home/.ssh"
echo '{ssh_key}' >> "$home/.ssh/authorized_keys"
chown -R {user}:staff "$home/.ssh"
chmod 700 "$home/.ssh"
chmod 600 "$home/.ssh/authorized_keys"
echo "wjtest: the guest is ready for SSH"
