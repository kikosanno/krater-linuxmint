#!/usr/bin/env bash
# Optional Linux hardware tuning for Krater (RX 7900 XTX COMPUTE profile + Ryzen performance governor + 16 GiB memlock cap).
# Run once with:  sudo bash krater/apply_system_tuning.sh
set -euo pipefail

if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
    echo "Please run with sudo: sudo bash krater/apply_system_tuning.sh" >&2
    exit 1
fi

TARGET_USER="${SUDO_USER:-$(logname 2>/dev/null || true)}"
if [[ -z "$TARGET_USER" || "$TARGET_USER" == "root" ]]; then
    echo "Run this command from your regular desktop user account via sudo (not a direct root login)." >&2
    exit 1
fi
if [[ ! "$TARGET_USER" =~ ^[a-z_][a-z0-9_-]*[$]?$ ]]; then
    echo "Invalid username detected: $TARGET_USER" >&2
    exit 1
fi

echo "== 1/3  Setting safe 16 GiB memlock cap for $TARGET_USER"
# 16 GiB (16777216 KiB) covers Krater's pinned buffers & conversation cache (~8-10 GiB max)
# while preventing any runaway process from locking all system RAM.
cat > /etc/security/limits.d/99-krater-memlock.conf <<EOF
$TARGET_USER soft memlock 16777216
$TARGET_USER hard memlock 16777216
EOF
chmod 644 /etc/security/limits.d/99-krater-memlock.conf

echo "== 2/3  Installing boot-time GPU COMPUTE profile + CPU performance governor service"
cat > /usr/local/sbin/krater-hw-tune <<'EOF'
#!/usr/bin/env bash
set -euo pipefail

# Switch AMD Radeon 24 GB+ dGPU (e.g. RX 7900 XTX) to COMPUTE power profile (index 5)
# so GFXCLK/FCLK stay responsive between short speculative-decode bursts.
for card in /sys/class/drm/card*/device; do
    [[ -r "$card/mem_info_vram_total" ]] || continue
    total="$(cat "$card/mem_info_vram_total" 2>/dev/null || echo 0)"
    if (( total > 16000000000 )); then
        if [[ -w "$card/power_dpm_force_performance_level" && -w "$card/pp_power_profile_mode" ]]; then
            echo manual > "$card/power_dpm_force_performance_level"
            echo 5 > "$card/pp_power_profile_mode"
            echo "Set $card to COMPUTE power profile (5)"
        fi
    fi
done

# Set CPU scaling governor to performance where supported.
for gov in /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor; do
    [[ -w "$gov" ]] && echo performance > "$gov" || true
done
EOF
chmod 755 /usr/local/sbin/krater-hw-tune

cat > /etc/systemd/system/krater-hw-tune.service <<'EOF'
[Unit]
Description=Krater Hardware Tuning (AMD GPU COMPUTE profile + CPU performance governor)
After=multi-user.target

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/krater-hw-tune
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF

echo "== 3/3  Enabling and applying hardware tuning"
systemctl daemon-reload
systemctl enable --now krater-hw-tune.service

if command -v powerprofilesctl >/dev/null 2>&1; then
    su - "$TARGET_USER" -c "powerprofilesctl set performance" >/dev/null 2>&1 || true
fi

echo ""
echo "Done! Hardware tuning is active now and persists across reboots."
echo "Log out and back in (or reboot) once for the 16 GiB memlock limit to take effect."
