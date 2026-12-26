package main

import (
	"os"

	"editgo/internal/forger"
)

func main() {
	os.Exit(forger.Run("write", os.Args[1:]))
}
