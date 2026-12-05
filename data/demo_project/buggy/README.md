# Demo defect: member shipping boundary

Members should receive free shipping from 3,000 minor units. The defect snapshot keeps the
5,000 threshold for every customer, so a member at exactly 3,000 is charged 300.

The regression test must check both sides of the boundary:

- 2,999 -> 300
- 3,000 -> 0

The same test must fail on this buggy snapshot and pass on the fixed snapshot.
