package main

import (
	"os"

	"editgo/internal/forger"
)

func main() {
	os.Exit(forger.Run("glob", os.Args[1:]))
}
