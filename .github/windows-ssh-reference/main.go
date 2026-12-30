// A one-session loopback peer. No shell, forwarding, service, or persisted identity.
package main

import (
	"bufio"
	"bytes"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"fmt"
	"net"
	"os"
	"strings"
	"time"

	"golang.org/x/crypto/ssh"
)

func exercise(ch ssh.Channel) error {
	in := bufio.NewReader(ch)
	for i, enabled := range []bool{false, true, false, true} {
		controls := ""
		if i != 0 {
			suffix := "l"
			if enabled {
				suffix = "h"
			}
			controls = "\x1b[?1004" + suffix + "\x1b[?2004" + suffix
		}
		if _, err := fmt.Fprintf(ch, "%s\x1b[?1004$p\x1b[?2004$p\x1b[H%d", controls, i); err != nil {
			return err
		}
		got, err := in.ReadBytes('!')
		if err != nil {
			return fmt.Errorf("phase %d: read input (%x): %w", i, got, err)
		}
		mode := 2
		if enabled {
			mode = 1
		}
		focusOn, focusOff := []byte("\x1b[?1004;1$y"), []byte("\x1b[?1004;2$y")
		paste := []byte(fmt.Sprintf("\x1b[?2004;%d$y", mode))
		focusState := 0
		pasteReply, report := false, false
		for {
			switch {
			case focusState == 0 && bytes.HasPrefix(got, focusOn):
				got, focusState = got[len(focusOn):], 1
			case focusState == 0 && bytes.HasPrefix(got, focusOff):
				got, focusState = got[len(focusOff):], 2
			case !pasteReply && bytes.HasPrefix(got, paste):
				got, pasteReply = got[len(paste):], true
			case enabled && (bytes.HasPrefix(got, []byte("\x1b[I")) || bytes.HasPrefix(got, []byte("\x1b[O"))):
				got, report = got[3:], true
			default:
				goto validated
			}
		}
	validated:
		if focusState == 0 || !pasteReply || (enabled && (focusState != 1 || !report)) {
			return fmt.Errorf("phase %d: focus state %d, expected paste reply %t, focus report %t", i, focusState, pasteReply, report)
		}
		want := []byte("one\r\ntwo\r\n\x1b[I!")
		if enabled {
			want = []byte("\x1b[200~one\r\ntwo\r\n\x1b[201~!")
		}
		if !bytes.Equal(got, want) {
			return fmt.Errorf("phase %d: received %x, expected %x", i, got, want)
		}
		fmt.Printf("phase %d: exact input, focus state=%d, paste state=%d\n", i, focusState, mode)
	}
	_, err := ch.SendRequest("exit-status", false, ssh.Marshal(struct{ Status uint32 }{0}))
	if err != nil {
		return err
	}
	return ch.CloseWrite()
}

func run() error {
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return err
	}
	signer, err := ssh.NewSignerFromKey(key)
	if err != nil {
		return err
	}
	config := &ssh.ServerConfig{NoClientAuth: true}
	config.AddHostKey(signer)
	l, err := net.ListenTCP("tcp4", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		return err
	}
	defer l.Close()
	if err := l.SetDeadline(time.Now().Add(20 * time.Second)); err != nil {
		return err
	}
	fmt.Printf("%d %s\n", l.Addr().(*net.TCPAddr).Port, strings.TrimSpace(string(ssh.MarshalAuthorizedKey(signer.PublicKey()))))
	c, err := l.AcceptTCP()
	if err != nil {
		return err
	}
	defer c.Close()
	if err := c.SetDeadline(time.Now().Add(50 * time.Second)); err != nil {
		return err
	}
	conn, sessions, globals, err := ssh.NewServerConn(c, config)
	if err != nil {
		return fmt.Errorf("SSH handshake: %w", err)
	}
	defer conn.Close()
	fmt.Println("host-key handshake and test authentication completed")
	go ssh.DiscardRequests(globals)
	for want := range sessions {
		if want.ChannelType() != "session" {
			_ = want.Reject(ssh.Prohibited, "test session only")
			continue
		}
		session, requests, err := want.Accept()
		if err != nil {
			return err
		}
		defer session.Close()
		for req := range requests {
			switch req.Type {
			case "pty-req":
				fmt.Println("remote PTY accepted")
				_ = req.Reply(true, nil)
			case "shell":
				_ = req.Reply(true, nil)
				go ssh.DiscardRequests(requests)
				return exercise(session)
			default:
				_ = req.Reply(false, nil)
			}
		}
	}
	return fmt.Errorf("no shell request")
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
