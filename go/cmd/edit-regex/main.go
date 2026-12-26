package main

import (
	"os"

	"editgo/internal/forger"
)

func main() {
	os.Exit(forger.Run("regex", os.Args[1:]))
}
