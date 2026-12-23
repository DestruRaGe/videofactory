# Daily automation (systemd user timer) — NOT installed yet

Install (run as your user, not root):

    mkdir -p ~/.config/systemd/user
    cp deploy/struja-episode.service deploy/struja-episode.timer ~/.config/systemd/user/
    systemctl --user daemon-reload
    systemctl --user enable --now struja-episode.timer
    loginctl enable-linger steva      # so it runs even when you are not logged in

Check / test:

    systemctl --user list-timers struja-episode.timer
    systemctl --user start struja-episode.service     # run one episode now
    journalctl --user -u struja-episode.service -n 100

Requirements at 07:00: PC powered on, llama-server router on :8080 (writer),
internet (news, edge-tts, Wikimedia). The OmniVoice backend is NOT needed
with tts.engine = "edge".
