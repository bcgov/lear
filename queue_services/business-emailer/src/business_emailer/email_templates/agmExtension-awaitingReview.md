# We have received your Annual General Meeting (AGM) extension request

---

BC Registries will review your submission and contact you with the results.

---

## Your AGM Extension Request Details

**Is this the first AGM?**
{{ 'Yes' if filing.isFirstAgm else 'No' }}

**AGM Year:**
{{ filing.year }}
{% if not filing.isFirstAgm %}
**Most recent annual reference date or AGM date:**
{{ prev_agm_ref_date }}
{% endif %}
**Has an extension already been granted for this AGM year?**
{{ 'Yes' if filing.extReqForAgmYear else 'No' }}
{% if filing.extReqForAgmYear %}
**Date of Extension Expiry:**
{{ expire_date_curr_ext }}
{% endif %}
---

[[business-registry-footer.md]]
