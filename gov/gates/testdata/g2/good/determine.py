"""Synthetic mock determiner: eligible iff monthly gross income <= the household-size limit."""
import json
import sys

LIMITS = {1: 1632, 2: 2215, 3: 2888, 4: 3483}

case = json.load(open(sys.argv[1]))
limit = LIMITS[case["household_size"]]
print(json.dumps({"eligible": case["monthly_gross_income"] <= limit, "limit": limit}))
