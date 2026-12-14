from exact_matching.patient_info.convertors.serum_creatinine_convertor import SerumCreatinineConvertor


class EgfrCalculator:
    @staticmethod
    def call(patient_info):
        scr = patient_info.serum_creatinine_level
        age = patient_info.patient_age
        gender = patient_info.gender
        if scr is None or float(scr) <= 0 or not age or not gender:
            return None

        # Normalise the supported spellings once, here, so every caller (the
        # record surface, the PROMOP row builder, an inline payload) agrees.
        # A non-string unit is unsupported, not an exception: the lenient
        # upstream path may leave a numeric value in the column.
        raw_units = patient_info.serum_creatinine_level_units
        if not isinstance(raw_units, str):
            return None
        units = raw_units.strip().lower()
        if units in ('umol/l', 'µmol/l', 'μmol/l'):
            units = 'micromoles/l'
        # The convertor treats a blank/unknown unit as "already mg/dL", which
        # would turn a µmol/L reading into a wildly wrong eGFR. Only the two
        # units the form can store are calculable.
        if units not in ('mg/dl', 'micromoles/l'):
            return None

        if gender.lower() == 'f':
            kappa = 0.7
            alpha = -0.241
            gender_factor = 1.012
        elif gender.lower() == 'm':
            kappa = 0.9
            alpha = -0.302
            gender_factor = 1.000
        else:
            return None

        scr_mg_dl = SerumCreatinineConvertor.call(scr, units, 'mg/dl')
        if not scr_mg_dl:
            return None

        scr_kappa_ratio = float(scr_mg_dl) / float(kappa)
        min_ratio = min(scr_kappa_ratio, 1)
        max_ratio = max(scr_kappa_ratio, 1)

        egfr = 142 * (min_ratio ** alpha) * (max_ratio ** -1.200) * (0.9938 ** age) * gender_factor
        return round(egfr, 2)
