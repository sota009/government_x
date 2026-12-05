"""Synthetic mock determiner with an off-by-one: income exactly at the limit is wrongly ineligible."""
import json
import sys

LIMITS = {1: 1632, 2: 2215, 3: 2888, 4: 3483}

case = json.load(open(sys.argv[1]))
limit = LIMITS[case["household_size"]]
print(json.dumps({"eligible": case["monthly_gross_income"] < limit, "limit": limit}))
