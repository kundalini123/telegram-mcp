package main

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"syscall"
	"time"

	"github.com/spf13/cobra"
)

// Keep authentication (including QR login) and unrelated commands in the
// unmodified, checksum-verified release installed next to this binary.
func upstreamPath() (string, error) {
	self, err := os.Executable()
	if err != nil {
		return "", err
	}
	return filepath.Join(filepath.Dir(self), "tg-upstream"), nil
}

func routeMediaCommands(root *cobra.Command) {
	before := root.PersistentPreRunE
	root.PersistentPreRunE = func(cmd *cobra.Command, args []string) error {
		switch cmd.Name() {
		case "upload", "album", "history":
			return before(cmd, args)
		}
		path, err := upstreamPath()
		if err != nil {
			return err
		}
		return syscall.Exec(path, os.Args, os.Environ())
	}
}

// An authenticated MTProto connection needs the current app ID for
// initConnection. Only login needs an app hash. Leave the account and its
// storage key unchanged so QR sessions from older installations still work.
func (a *app) mediaApp(ctx context.Context, st *accountState, rp runParams) (int, string, error) {
	if st.acc.AppID != 0 || st.acc.AppHash != "" || rp.auth != authUser || rp.authorize != nil {
		return effectiveCreds(st.acc)
	}
	path, err := upstreamPath()
	if err != nil {
		return 0, "", err
	}
	ctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	args := []string{"--config", a.configPath, "--account", st.label, "--output", "json", "devices"}
	cmd := exec.CommandContext(ctx, path, args...)
	if a.proxyURL != "" {
		cmd.Env = append(os.Environ(), "TG_PROXY="+a.proxyURL)
	}
	// Never log, persist or return the list of devices, even on failure.
	raw, err := cmd.Output()
	if err != nil {
		return 0, "", errors.New("could not check the active Telegram session with tg-upstream")
	}
	id, err := currentAppID(raw)
	return id, "", err
}

func currentAppID(raw []byte) (int, error) {
	var result struct {
		Schema int
		Data   struct {
			Current struct {
				Current bool
				AppID   int `json:"app_id"`
			}
		}
	}
	if err := json.Unmarshal(raw, &result); err != nil || result.Schema != 1 ||
		!result.Data.Current.Current || result.Data.Current.AppID <= 0 {
		return 0, errors.New("missing current Telegram session, check tg login")
	}
	return result.Data.Current.AppID, nil
}
