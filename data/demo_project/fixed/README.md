# Demo fix: member shipping boundary

The fixed snapshot applies a 3,000 free-shipping threshold to members while keeping 5,000 for
standard customers. The behavioral difference is intentionally narrow so the regression test
fails on a target assertion, not on imports or dependencies.
