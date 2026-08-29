from funcs.funcs import run_playground
import json
from openai import OpenAI
from database.config.config import settings


GRADER_INSTRUCTIONS = """
You are a strict evaluator for a Retrieval-Augmented Generation (RAG) system.

You will receive:
- a question
- whether the question is answerable
- the reference/ground-truth answer
- the answer produced by the RAG system

Evaluate ONLY whether the generated answer correctly answers the question
relative to the supplied ground truth.

Use exactly this scoring scale:

1.0 = Correct and sufficiently complete.
      The main answer is correct and all important information requested
      by the question is present.

0.5 = Partially correct.
      The main answer contains useful/correct information, but an important
      detail is missing, incomplete, ambiguous, or contains a relatively
      minor error.

0.0 = Incorrect.
      The main conclusion is wrong, the answer contradicts the ground truth,
      fabricates important information, answers a different question, or
      incorrectly abstains when the answer is available.

Important rules:

1. Do NOT require exact wording.
2. Semantic equivalence is what matters.
3. Do NOT penalize formatting, verbosity, Greek/English wording differences,
   or harmless extra information.
4. DO penalize extra information if it materially contradicts the ground truth.
5. A missing minor detail that was not requested by the question should not
   automatically reduce the score.
6. Evaluate what the QUESTION actually asks. The ground truth may contain
   additional contextual details that are not required.
7. If the question asks for multiple items and the answer omits one or more
   important items, normally use 0.5 rather than 1.
8. If the generated answer gets the central fact/conclusion wrong, use 0.
9. Links and citations are not evidence of correctness. Judge the actual answer.
10. Do not use outside knowledge. Treat the supplied ground truth as authoritative.

Return a short reason explaining the most important reason for the score.
"""

GRADE_SCHEMA = {
    "type": "json_schema",
    "name": "rag_grade",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "score": {
                "type": "number",
                "enum": [0, 0.5, 1]
            },
            "reason": {
                "type": "string"
            }
        },
        "required": ["score", "reason"],
        "additionalProperties": False
    }
}


def grade_answer(query:str, answerable:str, ground_truth:str, generated_answer: str, model_name:str, client:OpenAI):
    prompt = f"""
QUESTION:
{query}

ANSWERABLE:
{answerable}

GROUND TRUTH:
{ground_truth}

GENERATED ANSWER:
{generated_answer}
"""

    response = client.responses.create(
        model = model_name,
        instructions = GRADER_INSTRUCTIONS,
        input = prompt,
        text = {
            'format': GRADE_SCHEMA
        }
    )
    
    return json.loads(response.output_text)

with open('rag_eval_ece_upatras_all.json','r',encoding='utf-8') as f:
    data = json.load(f)
        
queries = data['questions']

ar = []
for query in queries:

    question = query['question']
    answer = query['ground_truth_answer']
    answerable = query['answerable']
    
    prepared = run_playground(
        question = question,
        history=None,
        where = None,
        top_n = 20
    )    
    
    sources = prepared['sources']
    generated_answer = prepared['answer']
    
    model_name = "gpt-5.6"

    client = OpenAI(api_key=settings.OPENAI_KEY)
    
    grade = grade_answer(question, answerable, answer, generated_answer, model_name, client)
    print(grade)
    
    ar.append({
        'query': question,
        'sources': sources,
        'ground_truth': answer,
        'generated_answer': generated_answer,
        'grade': grade,
    })

        
with open('rag_eval_res.json','w',encoding='utf-8') as f:
    json.dump(ar, f, ensure_ascii=False, indent=2)

    
ar_ = []
for d in ar:
    ar_.append({
        'query': d['query'] ,
        'grade': d['grade'],
        'generated_answer': d['generated_answer'],
        'ground_truth': d['ground_truth']  
    })
    
with open('rag_eval_res_only_answers.json','w',encoding='utf-8') as f:
    json.dump(ar_, f, ensure_ascii=False, indent=2)


ar = []
counter = {'0':0, '1':0}
for d in ar_:
    grade = d['grade']['score']
    
    if grade == 1: counter[str(grade)] +=1
    elif grade == 0: 
        counter[str(grade)] +=1
    else: 
        if str(grade) not in counter.keys(): counter[str(grade)] = 0
        counter[str(grade)] +=1
    
    
    
    if grade != 1:
        ar.append(d)
    
with open('rag_eval_res_only_answers_2.json','w',encoding='utf-8') as f:
    json.dump(ar, f, ensure_ascii=False, indent=2)

    
print(counter)