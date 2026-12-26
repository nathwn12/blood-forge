package main

import (
	"os"

	"editgo/internal/forger"
)

func main() {
	os.Exit(forger.Run("read", os.Args[1:]))
}
