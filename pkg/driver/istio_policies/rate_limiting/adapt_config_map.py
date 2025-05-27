import sys

how_much=600_000

with open('gen_0_rate_limiter_adapted.yaml', 'a') as f:
    for function_url in range(1, len(sys.argv)):
        f.write(f"      - key: header_match\n")
        f.write(f'        value: \"{function_url}\"\n')
        f.write(f"        rate_limit:\n")
        f.write(f"          unit: minute\n")
        f.write(f"          requests_per_unit: {how_much}\n")
