"""Trial condition codes whose patient answer moved out of the conditions list.

promop#3055 / migration 0388 removed both from
`PatientRecord.preexisting_conditions`: pregnancy/breastfeeding now lives in
`no_pregnancy_or_lactation_status`, and Performance Status has no equivalent CB
can read. CB's trial vocabulary still names both, so the matcher and the search
filter must answer them from the dedicated field (or as unknown). A code the
patient's conditions list still records remains definite evidence and wins — the
trial code is never satisfied merely by absence from the list.
"""
PREGNANCY_CONDITION = 'pregnancyOrBreastfeeding'
PERFORMANCE_STATUS_CONDITION = 'performanceStatus'
