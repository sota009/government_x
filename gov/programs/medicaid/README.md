# Medicaid adult expansion pack

This pack lets a ClearPath worker add the Medicaid adult expansion program from data alone. It has one rules table and five synthetic fixtures in the same shape as `gov/fixtures/`.

- `rules/medicaid_adult_expansion_2026.yaml` holds the 2026 monthly income limits at 138% FPL for household sizes 1 to 8.
- `fixtures/dev/` holds 3 fixtures that workers may read.
- `fixtures/hidden/` holds 2 fixtures that only the factory reads when it runs gate G2. Workers must not open, copy, or list this directory.

The fixture schema is in [fixtures/README.md](fixtures/README.md). The task that uses this pack is [gov/tasks/add-medicaid-program.md](../../tasks/add-medicaid-program.md).

## Rule

An applicant is eligible when `monthly_gross_income <= monthly_limit[household_size]`. 42 CFR 435.119 sets the adult group at 133% FPL. 42 CFR 435.603(d)(4) subtracts 5 percentage points of FPL from MAGI-based income, so the effective limit is 138% FPL. The pack uses monthly gross income in place of MAGI.

## Source

Each limit is copied from the 138% column of the "Dollars Per Month" table for the 48 contiguous states, on page 2 of the [ASPE 2026 detailed poverty guidelines PDF](https://aspe.hhs.gov/sites/default/files/documents/b1bfa16b20ae9b89d525bc35de7c1643/detailed-guidelines-2026.pdf). The [ASPE poverty guidelines page](https://aspe.hhs.gov/topics/poverty-economic-mobility/poverty-guidelines) states that the same table covers D.C. HHS published the 2026 guidelines at 91 FR 1797 on January 15, 2026, effective January 13, 2026.

One point is unverified. ASPE leaves rounding to each program, and this pack does not confirm how any state rounds income or limits. The pack uses the ASPE values unchanged.

To check a limit, open page 2 of the PDF and compare rows 1 to 8 of the 138% column with `monthly_limit`.
