//go:build !windows

package main

import "fmt"

func main() {
	fmt.Println("evolvmem-tray is supported on Windows desktop only")
}
