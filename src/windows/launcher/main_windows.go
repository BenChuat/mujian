//go:build windows

// This executable stays beside deck.json even when the folder is moved to a USB drive.
package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"sort"
	"strings"
	"syscall"
	"unsafe"
)

type address struct {
	Name     string `json:"name"`
	IP       string `json:"ip"`
	Hotspot  bool   `json:"hotspot,omitempty"`
	priority int
}

// Prefix of the documented IP_ADAPTER_ADDRESSES_LH ABI through FriendlyName.
type adapter struct {
	length, index                                           uint32
	next                                                    *adapter
	name, unicast, anycast, multicast, dnsServer, dnsSuffix uintptr
	description, friendly                                   *uint16
}

func wideString(p *uint16) string {
	if p == nil {
		return ""
	}
	n := 0
	for *(*uint16)(unsafe.Add(unsafe.Pointer(p), n*2)) != 0 {
		n++
	}
	return syscall.UTF16ToString(unsafe.Slice(p, n))
}

func descriptions() map[uint32]string {
	result := make(map[uint32]string)
	size := uint32(16 * 1024)
	query := syscall.NewLazyDLL("iphlpapi.dll").NewProc("GetAdaptersAddresses")
	for i := 0; i < 3; i++ {
		buf := make([]byte, size)
		rc, _, _ := query.Call(syscall.AF_INET, 0, 0, uintptr(unsafe.Pointer(&buf[0])), uintptr(unsafe.Pointer(&size)))
		if rc == 111 {
			continue
		} // ERROR_BUFFER_OVERFLOW when the interface list changes.
		if rc != 0 {
			break
		}
		for cur := (*adapter)(unsafe.Pointer(&buf[0])); cur != nil; cur = cur.next {
			result[cur.index] = strings.ToLower(wideString(cur.description))
		}
		break
	}
	return result
}

func addresses() ([]address, error) {
	list, err := net.Interfaces()
	if err != nil {
		return nil, err
	}
	// A UDP connect selects an interface using the OS routing table without sending a datagram.
	primary := ""
	if route, err := net.DialUDP("udp4", nil, &net.UDPAddr{IP: net.IPv4(192, 0, 2, 1), Port: 9}); err == nil {
		primary = route.LocalAddr().(*net.UDPAddr).IP.String()
		route.Close()
	}
	descr := descriptions()
	result := []address{}
	for _, card := range list {
		if card.Flags&net.FlagUp == 0 || card.Flags&net.FlagLoopback != 0 {
			continue
		}
		ips, err := card.Addrs()
		if err != nil {
			continue
		}
		d := descr[uint32(card.Index)]
		direct := strings.Contains(d, "wi-fi direct") || strings.Contains(d, "wifi direct")
		for _, a := range ips {
			ip, _, err := net.ParseCIDR(a.String())
			if err != nil || ip.To4() == nil || !ip.IsGlobalUnicast() || ip.IsLinkLocalUnicast() {
				continue
			}
			score := 0
			if ip.String() == primary {
				score += 4
			}
			if ip.IsPrivate() {
				score++
			}
			if strings.Contains(d, "virtual") || strings.Contains(d, "vpn") || strings.Contains(d, "tunnel") {
				score -= 8
			}
			result = append(result, address{card.Name, ip.String(), direct, score})
		}
	}
	sort.SliceStable(result, func(i, j int) bool { return result[i].priority > result[j].priority })
	return result, nil
}

func run(root string, args []string) error {
	if len(args) == 1 && args[0] == "--addresses" {
		rows, err := addresses()
		if err != nil {
			return err
		}
		return json.NewEncoder(os.Stdout).Encode(map[string]any{"addresses": rows})
	}
	python := filepath.Join(root, "runtime", "python.exe")
	mode := []string{"-X", "utf8", "-B"}
	switch {
	case len(args) == 0:
		if _, err := os.Stat(filepath.Join(root, "deck.json")); err != nil {
			return errors.New("未找到课件信息。请先完整解压放映包，再双击打开。")
		}
		mode = append(mode, "-m", "offline_host", "--package", root)
	case len(args) == 1 && args[0] == "--hotspot":
		mode = append(mode, filepath.Join(root, "runtime", "hotspot.py"))
	default:
		return errors.New("请双击本程序打开离线放映。")
	}
	child := exec.Command(python, mode...)
	child.Dir, child.Stdin, child.Stdout, child.Stderr = root, os.Stdin, os.Stdout, os.Stderr
	// Windows also delivers Ctrl+C directly to the child in this console.
	sig := make(chan os.Signal, 1)
	signal.Notify(sig, os.Interrupt)
	defer signal.Stop(sig)
	return child.Run()
}

func main() {
	syscall.NewLazyDLL("kernel32.dll").NewProc("SetConsoleOutputCP").Call(65001)
	exe, err := os.Executable()
	if err == nil {
		err = run(filepath.Dir(exe), os.Args[1:])
	}
	if err != nil {
		if len(os.Args) > 1 {
			json.NewEncoder(os.Stdout).Encode(map[string]any{"ok": false, "error": err.Error()})
		} else {
			message, _ := syscall.UTF16PtrFromString(fmt.Sprintf("幕间离线放映未能启动。\n%s", err))
			title, _ := syscall.UTF16PtrFromString("幕间放映")
			syscall.NewLazyDLL("user32.dll").NewProc("MessageBoxW").Call(0, uintptr(unsafe.Pointer(message)), uintptr(unsafe.Pointer(title)), 16)
		}
		os.Exit(1)
	}
}
