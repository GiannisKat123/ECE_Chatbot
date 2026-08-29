import tiktoken
import re
from chunking_evaluation import BaseChunker
from chunking_evaluation.chunking import RecursiveTokenChunker
from typing import Union, Literal, AbstractSet, Collection, Callable
from langchain_text_splitters import RecursiveCharacterTextSplitter
import numpy as np
from attr import dataclass
from ollama import chat
from tqdm import tqdm
from functools import partial
from chromadb.utils import embedding_functions
from openai import OpenAI
from database.config.config import settings

encoding = tiktoken.get_encoding('cl100k_base')
MAX_TOKENS = 8191


def num_tokens(text:str) -> int: return len(encoding.encode(text))

@dataclass(frozen=True)
class Tokenizer:
    chunk_overlap: int
    tokens_per_chunk: int
    decode: Callable[[list[int]], str]
    encode: Callable[[str], list[int]]
    
def split_text_on_tokens(text:str, tokenizer: Tokenizer) -> list[str]:
    chunks = []
    input_ids = tokenizer.encode(text)
    start_idx = 0
    cur_idx = min(start_idx + tokenizer.tokens_per_chunk, len(input_ids))
    chunk_ids = input_ids[start_idx: cur_idx]
    while start_idx < len(input_ids):
        chunks.append(tokenizer.decode(chunk_ids))
        if cur_idx == len(input_ids): break
        start_idx += tokenizer.tokens_per_chunk - tokenizer.chunk_overlap
        cur_idx = min(start_idx + tokenizer.tokens_per_chunk, len(input_ids))
        chunk_ids = input_ids[start_idx: cur_idx]
    return chunks

class SentenceChunker(BaseChunker):
    def __init__(self, sentences_per_chunk: int = 3):
        self.sentences_per_chunk = sentences_per_chunk
    
    def split_text(self, text:str) -> list[str]:
        if not text: return []
        
        sentences = re.split(r'(?<=[.!?])\s+',text)
        chunks = []
        for i in range(0, len(sentences), self.sentences_per_chunk):
            chunk = ' '.join(sentences[i: i + self.sentences_per_chunk]).strip()
            chunks.append(chunk)
        
        valid_chunks = [c for c in chunks if isinstance(c,str) and c.strip()]
        if not valid_chunks: raise ValueError("No valid string chunks to embed")
        
        for c in valid_chunks:
            if num_tokens(c) > MAX_TOKENS: raise ValueError('Bigger than max tokens')
            
        return valid_chunks    
    
class CharacterChunker(BaseChunker):
    def __init__(self, chars_per_chunk:int = 1000, overlap: int = 0):
        self.chars_per_chunk = chars_per_chunk
        self.overlap = overlap
    
    def split_text(self, text:str) -> list[str]:
        if not text: return []
        chunks = []
        start = 0
        step = max(1, self.chars_per_chunk - self.overlap)
        
        while start < len(text):
            end = min(start + self.chars_per_chunk, len(text))
            chunk = text[start:end]
            chunks.append(chunk)
            start += step
        return chunks
    
class TokenChunker(BaseChunker):
    def __init__(
        self, 
        tokens_per_chunk: int = 500, 
        overlap: int = 0, 
        encoding_model: str = 'cl100k_base', 
        allowed_special: Union[Literal['all'], AbstractSet[str]] = set(),
        disallowed_special: Union[Literal['all'], Collection[str]] = 'all'
    ):
        self.tokens_per_chunk = tokens_per_chunk
        self.overlap = overlap  
        self.tokenizer = tiktoken.get_encoding(encoding_model)
        self.allowed_special = allowed_special
        self.disallowed_special = disallowed_special
    
    def split_text(self, text:str) -> list[str]:
        tokenizer = Tokenizer(
            chunk_overlap=self.overlap,
            tokens_per_chunk=self.tokens_per_chunk,
            decode = partial(self.tokenizer.decode, errors='ignore'),
            encode = partial(
                self.tokenizer.encode,
                allowed_special = self.allowed_special, 
                disallowed_special= self.disallowed_special
            )
        )
        
        return split_text_on_tokens(text, tokenizer)
    
class RecursiveCharacterChunker(BaseChunker):
    def __init__(self, chars_per_chunk: int = 1000, overlap:int = 0):
        self.chars_per_chunk = chars_per_chunk
        self.overlap = overlap
        
    def split_text(self, text:str) -> list[str]:
        splitter = RecursiveCharacterTextSplitter(
            chunk_size = self.chars_per_chunk,
            chunk_overlap = self.overlap,
            separators=["\n\n", "\n", ".", "?", "!", " ", ""]
        )
        
        return splitter.split_text(text)
    
class ResTokenChunker(BaseChunker):
    def __init__(self, tokens_per_chunk: int = 1000, overlap:int = 0, encoding_model: str = 'cl100k_base'):
        self.tokens_per_chunk = tokens_per_chunk
        self.overlap = overlap
        self.encoding_model = encoding_model
        
    def split_text(self, text:str) -> list[str]:
        splitter = RecursiveTokenChunker(
            chunk_size = self.tokens_per_chunk,
            chunk_overlap = self.overlap,
            separators=["\n\n", "\n", ".", "?", "!", " ", ""]
        )
        
        return splitter.split_text(text)
       
class KamradtChunker(BaseChunker):
    def __init__(
        self,
        avg_chunk_size: int = 500,
        min_chunk_size: int = 50,
        encoding_model: str = 'cl100k_base',
        embedding_model: str = None,
        length_function = None
    ):
        self.avg_chunk_size = avg_chunk_size
        self.min_chunk_size = min_chunk_size
        self.encoding_model = encoding_model
        if embedding_model is None: self.embedding_model = get_openai_embedding_function()
        else:self.embedding_model = embedding_functions.SentenceTransformerEmbeddingFunction(model_name = embedding_model)
        self.length_function = length_function if length_function is not None else self.count_tokens
        
        self.splitter = RecursiveTokenChunker(
            chunk_size = min_chunk_size, 
            chunk_overlap = 0, 
            length_function = self.length_function
        )
        
    def count_tokens(self, text: str) -> int:
        encoder = tiktoken.get_encoding(self.encoding_model)
        return len(encoder.encode(text))
    
    def combine_sentences(self, sentences:list, buffer_size:int = 1):
        for i in range(len(sentences)):
            combined_sentence = ''
            for j in range(i - buffer_size, i):
                if j >= 0:
                    combined_sentence += sentences[j]['sentence'] + ' '
            combined_sentence += sentences[i]['sentence']
            
            for j in range(i+1, i+1+buffer_size):
                if j < len(sentences):
                    combined_sentence += ' ' + sentences[j]['sentence']
            
            sentences[i]['combined_sentence'] = combined_sentence
            
        return sentences
    
    def calculate_cosine_distances(self, sentences):
        BATCH_SIZE = 500
        distances = []
        embedding_matrix = None
        for i in range(0, len(sentences), BATCH_SIZE):
            batch_sentences = sentences[i:i + BATCH_SIZE]
            batch_sentences = [sentence['combined_sentence'] for sentence in sentences]
            embeddings = self.embedding_model(batch_sentences)
            
            batch_embedding_matrix = np.array(embeddings)
            if embedding_matrix is None: embedding_matrix = batch_embedding_matrix
            else: embedding_matrix = np.concatenate((embedding_matrix, batch_embedding_matrix), axis=0)
            
        norms = np.linalg.norm(embedding_matrix, axis=1, keepdims=True)
        embedding_matrix = embedding_matrix/norms
        
        similarity_matrix = np.dot(embedding_matrix, embedding_matrix.T)
        
        for i in range(len(sentences) - 1):
            similarity = similarity_matrix[i, i + 1]
            distance = 1 - similarity
            distances.append(distance)
            sentences[i]['distance_to_next'] = distance
        
        return distances, sentences
    
    def split_text(self, text:str) -> list[str]:
        sentences_strips = self.splitter.split_text(text)
        sentences = [{'sentence': x, 'index':i} for i,x in enumerate(sentences_strips)]
        sentences = self.combine_sentences(sentences, 3)
        combined_sentences = [x['combined_sentence'] for x in sentences]
        distances, sentences = self.calculate_cosine_distances(sentences)
        
        total_tokens = sum(self.length_function(sentence['sentence']) for sentence in sentences)
        avg_chunk_size = self.avg_chunk_size
        number_of_chunks = total_tokens//avg_chunk_size
        
        lower_limit = 0.0
        upper_limit = 1.0

        distances_np = np.array(distances)
        
        while upper_limit - lower_limit > 1e-6:
            threshold = (upper_limit + lower_limit) / 2.0
            num_points_above_threshold = np.sum(distances_np > threshold)
            
            if num_points_above_threshold > number_of_chunks: lower_limit = threshold
            else: upper_limit = threshold
            
        indices_above_thresh = [i for i,x in enumerate(distances) if x > threshold]
        
        start_index = 0
        chunks = []
        
        for index in indices_above_thresh:
            end_index = index
            
            group = sentences[start_index:end_index + 1]
            combined_text = ' '.join([d['sentence'] for d in group])
            chunks.append(combined_text)
            
            start_index = index + 1
            
        if start_index < len(sentences):
            combined_text = ' '.join([d['sentence'] for d in sentences[start_index:]])
            chunks.append(combined_text)
            
        return chunks

class ClusterChunker(BaseChunker):
    def __init__(
        self,
        max_chunk_size = 400,
        min_chunk_size = 50,
        embedding_model: str = None,
        length_function = None,
    ):
        if embedding_model is None: self.embedding_model = get_openai_embedding_function()
        else: self.embedding_model = embedding_functions.SentenceTransformerEmbeddingFunction(model_name = embedding_model)
        self.chunk_size = max_chunk_size
        self.min_chunk_size = min_chunk_size
        self.length_function = length_function if length_function is not None else self.token_count
        self.max_cluster = max_chunk_size // min_chunk_size
        self.splitter = RecursiveTokenChunker(
            chunk_size = min_chunk_size,
            chunk_overlap = 0,
            length_function = self.length_function,
            separators = ["\n\n", "\n", ".", "?", "!", " ", ""]
        )
        
    def token_count(self, text:str) -> int:
        encoding = tiktoken.get_encoding('cl100k_base')
        return len(encoding.encode(text, disallowed_special=()))
    
    def get_similarity_matrix(self, embedding_model, sentences):
        BATCH_SIZE = 500
        N = len(sentences)
        embedding_matrix = None
        for i in range(0, N, BATCH_SIZE):
            batch_sentences = sentences[i: i + BATCH_SIZE]
            embeddings = embedding_model(batch_sentences)
            batch_embedding_matrix = np.array(embeddings)
            if embedding_matrix is None: embedding_matrix = batch_embedding_matrix
            else: embedding_matrix = np.concatenate((embedding_matrix, batch_embedding_matrix))
        embedding_matrix = embedding_matrix / np.linalg.norm(embedding_matrix, axis=1, keepdims=True)
        similarity_matrix = np.dot(embedding_matrix, embedding_matrix.T)
        return similarity_matrix
    
    def calculate_reward(self, matrix, start:int, end:int):
        sub_matrix = matrix[start: end+1, start:end+1]
        return np.sum(sub_matrix)
    
    def optimal_segmentation(self, matrix, max_cluster_size:int, window_size:int = 3):
        mean_value = np.mean(matrix[np.triu_indices(matrix.shape[0], k=1)])
        matrix -= mean_value
        np.fill_diagonal(matrix, 0)
        
        n = matrix.shape[0]
        dp = np.zeros(n)
        segmentation = np.zeros(n, dtype = int)
        
        for i in range(n):
            for size in range(1, max_cluster_size + 1):
                if i - size + 1 >= 0:
                    reward = self.calculate_reward(matrix, i - size + 1, i)
                    adjusted_reward = reward
                    if i - size >= 0: adjusted_reward += dp[i - size]
                    if adjusted_reward > dp[i]: 
                        dp[i] = adjusted_reward
                        segmentation[i] = i - size + 1
        clusters = []
        i = n - 1
        while i >= 0:
            start = segmentation[i]
            clusters.append((start, i))
            i = start - 1
        clusters.reverse()
        return clusters
    
    def split_text(self, text:str) -> list[str]:
        sentences = self.splitter.split_text(text)
        similarity_matrix = self.get_similarity_matrix(self.embedding_model, sentences)
        clusters = self.optimal_segmentation(similarity_matrix, self.max_cluster)
        docs = [' '.join(sentences[start:end + 1]) for start,end in clusters]
        return docs
    
class LLMSemanticChunker(BaseChunker):
    def __init__(self, model_type: str, llm_model: str, api_key: str = None):
        self.model_type = model_type
        self.llm_model = llm_model
        
        if self.model_type == 'openai':
            self.client = OpenAI(api_key = api_key)
        
        self.splitter = RecursiveTokenChunker(
            chunk_size = 50,
            chunk_overlap = 0,
            length_function = self.token_count
        )
        
    def token_count(self, text: str) -> int:
        encoder = tiktoken.get_encoding('cl100k_base')
        return len(encoder.encode(text))
    
    def get_prompt(self, chunked_input, current_chunk: int = 0, invalid_response = None):
        messages = [
            {
                "role": "system", 
                "content": (
                    "You are an assistant specialized in splitting text into thematically consistent sections. "
                    "The text has been divided into chunks, each marked with <|start_chunk_X|> and <|end_chunk_X|> tags, where X is the chunk number. "
                    "Your task is to identify the points where splits should occur, such that consecutive chunks of similar themes stay together. "
                    "Respond with a list of chunk IDs where you believe a split should be made. For example, if chunks 1 and 2 belong together but chunk 3 starts a new topic, you would suggest a split after chunk 2. THE CHUNKS MUST BE IN ASCENDING ORDER."
                    "Your response should be in the form: 'split_after: 3, 5'."
                )
            },
            {
                "role": "user", 
                "content": (
                    "CHUNKED_TEXT: " + chunked_input + "\n\n"
                    "Respond only with the IDs of the chunks where you believe a split should occur. YOU MUST RESPOND WITH AT LEAST ONE SPLIT. THESE SPLITS MUST BE IN ASCENDING ORDER AND EQUAL OR LARGER THAN: " + str(current_chunk)+"." + (f"\n\The previous response of {invalid_response} was invalid. DO NOT REPEAT THIS ARRAY OF NUMBERS. Please try again." if invalid_response else "")
                )
            },
        ]
        return messages
    
    def split_text(self, text:str) -> list[str]:
        chunks = self.splitter.split_text(text)
        split_indices = []
        short_cut = len(split_indices) > 0
        current_chunk = 0
        with tqdm(total = len(chunks), desc = 'Processing chunks') as pbar:
            while True and not short_cut:
                if current_chunk >= len(chunks) - 4: break
                token_count = 0
                chunked_input = ''
                for i in range(current_chunk, len(chunks)):
                    token_count += self.token_count(chunks[i])
                    chunked_input += f"<|start_chunk_{i+1}|>{chunks[i]}<|end_chunk_{i+1}|>"
                    if token_count > 800: break
                messages = self.get_prompt(chunked_input, current_chunk)
                while True:
                    if self.model_type == 'ollama':
                        response = chat(
                            self.model,
                            messages,
                            options = {
                                'max_tokens': 200,
                                'temperature': 0.2
                            }
                        )
                        result_string = response.message.content
                    elif self.model_type == 'openai':
                        res = self.client.chat.completions.create(
                            model = self.llm_model,
                            messages = messages, 
                            max_tokens = 200, 
                            temperature = 0.2
                        )
                        result_string = res.choices[0].message.content
                        
                    matches = [l for l in result_string.split('\n') if 'split_after:' in l]
                    if not matches:
                        messages = self.get_prompt(chunked_input, current_chunk, result_string)
                        continue
                    split_after_line = matches[0]

                    numbers = re.findall(r'\d+', split_after_line)
                    numbers = list(map(int, numbers))
                    
                    if not (numbers != sorted(numbers) or any(number < current_chunk for number in numbers)): break
                    else:
                        messages = self.get_prompt(chunked_input, current_chunk, numbers)
                        print("Response: ", result_string)
                        print("Invalid response. Please try again")
                split_indices.extend(numbers)
                current_chunk = numbers[-1]
                if len(numbers) == 0: break
                pbar.update(current_chunk - pbar.n)
            
            pbar.close()
            chunks_to_split_after = [i-1 for i in split_indices]
            docs = []
            current_chunk = ''
            for i, chunk in enumerate(chunks):
                current_chunk += chunk + ' '
                if i in chunks_to_split_after:
                    docs.append(current_chunk.strip())
                    current_chunk = ''
            if current_chunk: docs.append(current_chunk.strip())
            return docs
                
def get_openai_embedding_function():
    try:
        embedding_function = embedding_functions.OpenAIEmbeddingFunction(
            api_key = settings.OPENAI_KEY,
            model_name = 'text-embedding-3-large'
        )
        
    except Exception as e:
        raise ValueError('You need to set an embedding function or set an OPENAI_API_KEY environment variable')
    return embedding_function