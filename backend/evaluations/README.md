# Labelled AI evaluation input

`labelled_complaints.template.csv` is header-only and contains no sample labels or fabricated results. A real evaluation file must contain one reviewed complaint per row with `language`, `category_true`, `category_pred`, `priority_true`, `priority_pred`, `location_condition`, and `image_condition`. Keep direct identifiers and complaint text out of shared evaluation files unless the dataset is approved for that use.

Run `python scripts/evaluate_ai.py path/to/approved-labelled-data.csv` from `backend/`. The report computes category and priority exact-match accuracy and supplied language/location/image-condition group counts and accuracies. No metrics are reported for an empty file. This evaluates predictions supplied in the CSV; it does not run or validate the model, and results must not be presented as general accuracy claims without a representative, independently labelled dataset.
