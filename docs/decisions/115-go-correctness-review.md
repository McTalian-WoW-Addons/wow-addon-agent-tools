**115. `code-correctness-reviewer` also takes Go, and reproduces only self-contained code.** Amends 102.

The same reviewer takes `.go` files: the procedure does not change per language, and linters cover style.

A Go probe is a copy of the functions in a standard-library `main.go`. The probe's `HOME` is empty, so there is no module cache, and a file outside the module cannot import its `internal` packages. What needs either is cited. Rejected: `go test -overlay` against the real module cache, which points a probe back into the user's home; fetching modules, which uses the network.

`go run` is limited to two parallel builds: with defaults, a many-core machine reaches the probe's task cap while compiling the standard library. Rejected: raising the cap for every probe.
