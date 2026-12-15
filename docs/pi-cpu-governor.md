# Raspberry Pi 4B stuck at 1.5 GHz when idle

Found on `rascitrus` (Pi 4B, passive heatsink, no fan, running Docker, Tailscale,
OpenVPN and Transmission). The dashboard showed 1.50 GHz and ~70 °C with the CPU
about 97% idle. The dashboard was right: the clock really was at maximum.

## Symptom

- `scaling_cur_freq` reads `1500000` while `top` shows ~97% idle.
- `time_in_state` shows ~96% of uptime at 1500000.
- Governor is `ondemand`, `force_turbo` is not set, `scaling_min_freq` is 600000.
- Stopping Transmission and `hwdash-reporter` changed nothing.

## Cause

Raspberry Pi OS tunes `ondemand` with `up_threshold=50` and
`sampling_down_factor=50` (assumed OS defaults; they were present on this Pi).
With `sampling_rate` at 100000 µs (100 ms), a burst makes the CPU hold its top speed
for 50 × 100 ms = about 5 seconds. Small periodic wake-ups (Docker, Tailscale,
VPN keepalives) arrive more often than that, so the clock never drops.
Not a hardware fault and not caused by the user. All four cores share one clock.

## Fix

Temporary (lost on reboot):

```
echo 1  | sudo tee /sys/devices/system/cpu/cpufreq/ondemand/sampling_down_factor
echo 80 | sudo tee /sys/devices/system/cpu/cpufreq/ondemand/up_threshold
```

Result: the clock fell to 600 MHz at once.

Permanent: a oneshot service that waits 90 s (the OS applies its own values after
boot) and then sets the two values.

```
sudo tee /etc/systemd/system/cpu-tune.service >/dev/null <<'EOF'
[Unit]
Description=Let ondemand governor idle
After=multi-user.target

[Service]
Type=oneshot
ExecStartPre=/bin/sleep 90
ExecStart=/bin/sh -c 'echo 1 > /sys/devices/system/cpu/cpufreq/ondemand/sampling_down_factor; echo 80 > /sys/devices/system/cpu/cpufreq/ondemand/up_threshold'

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable cpu-tune.service
```

Not yet verified after a reboot. Check two minutes after boot:
`cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq`.

## Revert

Immediately (back to the OS values):

```
echo 50 | sudo tee /sys/devices/system/cpu/cpufreq/ondemand/sampling_down_factor
echo 50 | sudo tee /sys/devices/system/cpu/cpufreq/ondemand/up_threshold
```

Permanently:

```
sudo systemctl disable --now cpu-tune.service
sudo rm /etc/systemd/system/cpu-tune.service
sudo systemctl daemon-reload
```

## Consequences

- Clock still ramps up within 100 ms under real load. Streaming and transfers are unaffected.
- Sustained work (for example video transcoding) still pins the clock at maximum.
- `up_threshold=80` ramps up a little later than 50. If the Pi feels sluggish, set it back to 50
  and keep `sampling_down_factor=1`; that is the setting that fixes the idle problem.
- More frequent clock changes. No wear or stability cost.
- First ~90 s after boot behaves as before.
- Expected gain: lower idle temperature and power. Confirm on the dashboard (target: well under 70 °C).

## Fallback

Cap the maximum clock (lost on reboot): `echo 1000000 | sudo tee /sys/devices/system/cpu/cpu0/cpufreq/scaling_max_freq`
