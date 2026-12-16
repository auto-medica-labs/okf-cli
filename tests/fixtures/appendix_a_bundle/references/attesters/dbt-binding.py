def attest(receipt):
    return {"ok": receipt.get("compiled_sql") is not None}
