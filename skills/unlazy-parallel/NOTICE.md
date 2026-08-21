# Attribution and modifications

This project is a modified fork of
[Leonxlnx/unlazy](https://github.com/Leonxlnx/unlazy), based on upstream commit
`ed9e8d2` and distributed under the MIT License.

The parallel modification was reconstructed from the
[AI LABS video](https://www.youtube.com/watch?v=c47uqR7XB_c) published on
20 August 2026 and then hardened independently. The fork adds:

- dependency-aware rolling dispatch instead of one-leaf lockstep;
- a machine-readable queue and zero-dependency validator;
- explicit path ownership with Git worktrees as the preferred isolation;
- forced parent re-verification with `gate-check --verify`;
- safe explicit gate selection and reuse of identical branch-level checks.

The Depth Tree, evidence-gate format, original checker and Stop hook are the
work of Leonxlnx. See `LICENSE` for terms.
