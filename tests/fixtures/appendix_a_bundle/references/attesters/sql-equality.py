def attest(receipt):
    return {"ok": receipt.get("executed_sql") is not None}
