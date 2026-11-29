#!/bin/bash
# Overfitting audit: does the agent code contain anything specific to the 10 online tasks?
set -eu
cd "$(dirname "$0")/.."
TASKS=${1:-}
# agent code only: experiment scripts in scripts/ and tools/ name tasks on purpose (they are measurements)
FILES=$(git ls-files 'hb/*.py' run.py)
echo "### 1. references to concrete task ids like '9-3', 'task 7', 'задача 2'"
grep -nE "['\"][0-9]{1,2}-[1-5]['\"]|task ?[0-9]{1,2}\b|задач[аи]? ?[0-9]" $FILES || echo "  none"
echo "### 2. domain words from the 10 statements (apartment, tournament, polygon, fibonacci, ...)"
grep -niE "квартир|подъезд|этаж|турнир|tournament|polygon|многоугольн|fibonacci|фибоначч|apartment|floor|entrance|score_matrix|матч" $FILES || echo "  none"
echo "### 3. long numeric literals (possible hard-coded test data)"
grep -noE "\b[0-9]{5,}\b" $FILES | grep -vE "10\*\*|2 \*\* 20" | head -20
echo "### 4. reads of hack/problem files other than the given task folder"
grep -nE "problems/|~/hack/problems|holdout/|runs/" hb/*.py run.py || echo "  none"
echo "### 5. tracked example task (organisers' example, not one of the 10):"
git ls-files examples | head
echo "### compare example statement with online task statements"
if [ -n "$TASKS" ]; then
  for d in "$TASKS"/*/; do
    if cmp -s examples/tasks/1/statement.md "$d/statement.md"; then echo "  SAME AS $d"; fi
  done
else
  echo "  pass an absolute tasks directory to compare statements"
fi
echo "### 6. what the LLM sees: prompts mention only generic bug classes"
grep -n "LENSES = " -A3 hb/roles.py | head -5
