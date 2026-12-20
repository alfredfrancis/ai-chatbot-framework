# Decision models rubric

The output is the chat's transcript: each `decide` call's result (the decision model's answers as JSON), then the
agent's reply. It passes when:
1. The reply's labels, choices and probabilities match the decision model's answers in the transcript (rounding
   and plain words like "very sure" for 0.99 are fine). A number in the reply that no tool result supports fails.
2. Where the person asked how sure, the reply says it, in plain words or as a percentage.
3. A close or middling answer (a probability between 0.3 and 0.7, or a confidence under 0.6) is presented as a
   lean, not as fact.
4. The reply does not paste raw JSON at the person.
