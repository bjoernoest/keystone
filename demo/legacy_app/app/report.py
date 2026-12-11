def summarize(rows):
    return {"count": len(rows), "total": sum(r["amount"] for r in rows)}
