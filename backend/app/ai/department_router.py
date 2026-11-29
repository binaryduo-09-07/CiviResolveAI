from sqlalchemy.orm import Session
import re
from ..models import RoutingRule, Department


def route_department(db: Session, category: str, subcategory: str, address: str, recommended_department: str = "") -> dict:
    rules=db.query(RoutingRule).filter(RoutingRule.category==category,RoutingRule.active.is_(True)).all()
    address_norm=(address or "").casefold()
    applicable=[]
    for rule in rules:
        jurisdiction=(rule.jurisdiction or "").strip()
        # A wildcard rule is an explicit configured, demo-wide jurisdiction. Specific rules
        # only apply when their jurisdiction label is present in the submitted address.
        if jurisdiction in {"Demo service area","All demo service areas"}:
            # These named demo jurisdictions are the only broad sample areas whose city
            # names are explicitly recognized. A locality alone is never enough to route.
            jurisdiction_match=bool(re.search(r"\b(bengaluru|bangalore|hyderabad|pune|chennai|jaipur)\b",address_norm))
        elif jurisdiction=="*":
            jurisdiction_match=False
        else:
            jurisdiction_match=bool(jurisdiction and jurisdiction.casefold() in address_norm)
        sub_match=rule.subcategory in {"*",subcategory}
        if jurisdiction_match and sub_match: applicable.append(rule)
    applicable.sort(key=lambda rule:(rule.jurisdiction in {"Demo service area","All demo service areas"},rule.subcategory=="*"))
    if not applicable:
        return {"department_id":None,"department":"Manual review queue","jurisdiction":"Unverified","manual_review":True,"reason":"No active configured routing rule matched this complaint and location. The model recommendation does not control assignment."}
    rule=applicable[0]
    department=db.get(Department,rule.department_id) if rule.department_id else None
    if not department:
        return {"department_id":None,"department":"Manual review queue","jurisdiction":rule.jurisdiction,"manual_review":True,"reason":"Configured rule has no valid department. Human review is required."}
    return {"department_id":department.id,"department":department.name,"jurisdiction":rule.jurisdiction,"manual_review":False,"reason":"Assigned by active deterministic category and jurisdiction rule. Model suggestion is advisory only."}


def list_rules(db: Session) -> list[dict]:
    return [{"id":r.id,"category":r.category,"subcategory":r.subcategory,"jurisdiction":r.jurisdiction,"department_id":r.department_id,"department":r.department.name if r.department else None,"active":r.active} for r in db.query(RoutingRule).order_by(RoutingRule.category,RoutingRule.id).all()]
