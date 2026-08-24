# Attribution and modifications

This project is a modified fork of
[Leonxlnx/unlazy](https://github.com/Leonxlnx/unlazy), based on upstream commit
`754d9a68109e39b836cc72a39fb9a823f9d6b613` and distributed under the MIT
License.

Earlier parallel modifications were reconstructed from the
[AI LABS video](https://www.youtube.com/watch?v=c47uqR7XB_c) published on
20 August 2026 and then hardened independently. Upstream 2.1 now contains the
rolling parallel pipelines, scoped ledgers, ownership leases, concurrent gate
checks, independent re-verification, and security hardening, so this fork keeps
that core rather than maintaining a second dispatcher. Its separate layer adds:

- a neutral Wayfinder schema 2.0 adapter with a content-hash lock;
- mandatory imported root gates that cannot be resolved by `ABANDON`;
- direct `CHECK-ARGV` execution without a command shell;
- the `unlazy-parallel` plugin identity and routing contract.

The Depth Tree, evidence-gate format, checker, pipeline coordination and Stop
hook are the work of Leonxlnx. See `LICENSE` for terms.
