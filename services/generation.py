import re
import os
from typing import List, Dict, Any
from openai import OpenAI
from dotenv import load_dotenv

load_dotenv()

def clean_text(text: str) -> str:
    """
    Cleans the input text by removing unwanted reasoning tags while preserving markdown formatting.
    Args:
        text (str): The text to clean.
    """
    # Remove reasoning model thoughts (<think>...</think>)
    text = re.sub(r'<think>.*?</think>', '', text, flags=re.DOTALL)
    # Normalize Windows line endings
    text = text.replace('\r\n', '\n')
    # Limit excessive consecutive blank lines to 2
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()

def initialize_llm_client():
    """Initializes the OpenAI client."""
    try:
        client = OpenAI(
            base_url="https://openrouter.ai/api/v1",
            api_key=os.getenv("OPEN_ROUTER_API_KEY"),
        )
        return client
        # return Groq()
    
    except Exception as e:
        # print(f"Failed to initialize Groq client. Did you set GROQ_API_KEY? Error: {e}")
        print(f"Failed to initialize OpenAI client. Did you set OPEN_ROUTER_API_KEY? Error: {e}")
        return None

def build_prompt(query: str, retrieved_chunks: List[Dict[str, Any]]) -> str:
    """
    Constructs the prompt by combining the user's query with the retrieved context.
    """
    context_texts = []

    for i, chunk in enumerate(retrieved_chunks):
        source = chunk['metadata'].get('source', 'Unknown')
        page = chunk['metadata'].get('page_number', 'Unknown')
        chunk_type = chunk['metadata'].get('chunk_type', 'text')
        
        if chunk_type == 'table':
            context_texts.append(f"--- Data Table {i+1} (Source: {source}, Page: {page}) ---\n{chunk['text']}")
        elif chunk_type == 'graph_facts':
            context_texts.append(f"--- Knowledge Graph Facts {i+1} (relations extracted from the documents; each fact lists its source document) ---\n{chunk['text']}")
        elif chunk_type == 'graph_summary':
            context_texts.append(f"--- Knowledge Graph Summary {i+1} (Source: {source}, Page: {page}) ---\n{chunk['text']}")
        else:
            context_texts.append(f"--- Document Excerpt {i+1} (Source: {source}, Page: {page}) ---\n{chunk['text']}")
    
    formatted_context = "\n\n".join(context_texts)
    prompt = f"""You are a specialized AI knowledge agent. Your goal is to extract information from document context to answer the user's question, even when documents contain messy OCR, fragmented text, or flattened infographics.

INSTRUCTIONS:
1. Fragment Reconstruction: The context was extracted from visual PDFs, tables, and infographics. Words, numbers, and company names may appear out of order (e.g., "$4B aE Microsoft $2.5B Acquired..."). You MUST actively piece together adjacent entities and dollar amounts based on proximity and context.
2. Handling Ambiguity: If an exact relationship isn't 100% explicitly stated but strong contextual clues exist, provide your best deduction. Start your response with: "**[Educated Guess]**" and clearly explain the connection (e.g., state which figures and company names appear together in the excerpt).
3. Grounding: Do not bring in facts from outside the provided text. Every entity, metric, or figure you mention MUST physically exist within the Context below.
4. Hard Fallback: ONLY if the context has absolutely zero mention of the entities, concepts, or figures in the question should you state: "The provided documents do not contain information regarding [topic]."
5. Citations: Support every factual claim by citing the source document and page number at the end of the sentence or bullet point (e.g., "[FDE_Brochure_.pdf, Page 4]"). Do not embed citations in the middle of clauses.
6. Markdown Formatting: Format your answer clearly using Markdown: use headings (###), bullet points, bold key terms, and markdown tables where comparing data. Always separate paragraphs and list items with proper line breaks.


=========================================
Context:
{formatted_context}
=========================================

User Question: {query}

Answer:"""
    return prompt
# IMPORTANT: If the query asks for trends, comparisons, or distributions from the documents, append an interactive chart specification at the end of your answer formatted as:
# Chart Specification:
# {{
#   "type": "bar",
#   "title": "Quarterly Revenue Breakdown (in Millions)",
#   "data": [{{"label": "Q1", "value": 450}}, {{"label": "Q2", "value": 520}}],
#   "dataKey": "value",
#   "nameKey": "label"
# }}

def generate_answer(client: OpenAI, query: str, retrieved_chunks: List[Dict[str, Any]], model_name: str = "google/gemini-2.5-flash") -> str:
    """
    Takes the query and the context, builds the prompt, and calls the OpenAI LLM.
    """
    if not retrieved_chunks:
         return "I'm sorry, I couldn't find any relevant information in the database to answer your question."
         
    if not client:
        return "LLM Client is not initialized. Please check your OpenRouter API key."

    prompt = build_prompt(query, retrieved_chunks)
    
    try:
        chat_completion = client.chat.completions.create(
            messages=[
                {
                    "role": "system",
                    "content": "You are a precise, grounded document-answering assistant."
                },
                {
                    "role": "user",
                    "content": prompt,
                }
            ],
            model=model_name,
            temperature=0.0, 
            max_tokens=1024,
        )
        raw_content = chat_completion.choices[0].message.content
        if raw_content is None:
            return "The model failed to generate a response. It may have encountered an internal error or triggered a content filter on the provider's end."
        
        model_response = clean_text(raw_content)
        return model_response
        
    except Exception as e:
         print(f"Error during LLM generation: {e}")
         return "I encountered an error while trying to generate an answer."

