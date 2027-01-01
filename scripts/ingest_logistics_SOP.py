import hashlib
import os
import json
from pathlib import Path
from dotenv import load_dotenv
import pandas as pd
import pypdf


from pinecone import Pinecone, ServerlessSpec
from langchain_openai import OpenAIEmbeddings
from langchain_pinecone import PineconeVectorStore
from langchain_text_splitters import RecursiveCharacterTextSplitter, MarkdownHeaderTextSplitter
from langchain_core.documents import Document

# supress the windows symlink warning noise completely
os.environ["HF_DUB_DISABLE_SYSLINKS_WARNING"] = "true"


# 1. Path Resolution and Setup
script_dir = Path(__file__).resolve().parent
project_root = script_dir.parent
load_dotenv(project_root / ".env")


PINECONE_API_KEY = os.getenv("PINECONE_API_KEY")

if not PINECONE_API_KEY:
    raise ValueError("PINECONE_API_KEY is not set in the environment variables.")

# Setup up clean production data cache path
cache_dir = project_root / "data" / "cache"
cache_dir.mkdir(parents=True, exist_ok=True)
HASH_CACHE_FILE = cache_dir / "ingestion_hash_cache.json"

hash_cache = {}

if HASH_CACHE_FILE.exists():
    try:
        with open(HASH_CACHE_FILE, "r") as f:
            hash_cache = json.load(f)
    except Exception as e:
        print(f"Error loading hash cache: {e}")
        hash_cache = {}


# 2 Dynamic Enviroment routing
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "Local").strip().upper()

if EMBEDDING_MODEL == "OPENAI":
    print("Using OpenAI for embeddings.(1536 Dimesnions...)")
    embeddings = OpenAIEmbeddings()
    INDEX_NAME = "fde-sop-index-openai"
    INDEX_DIMENSIONS = 1536

else:
    local_model_target = os.getenv("Local Embedding Target", "BAAI/bge-m3").strip()
    print("Using local embeddings.")
    from langchain_huggingface import HuggingFaceEmbeddings

    embeddings = HuggingFaceEmbeddings(
        model_name=local_model_target, model_kwargs={"device": "cpu"}
    )
    INDEX_NAME = "fde-sop-index-local"
    INDEX_DIMENSIONS = 1024


#3  Pinecone provisioning 
print(f"Connecting to Pinecone... {INDEX_NAME} with {INDEX_DIMENSIONS} dimensions.")
pc = Pinecone(api_key=PINECONE_API_KEY)

list_of_indexes = pc.list_indexes().names()

if INDEX_NAME in list_of_indexes:
    desc = pc.describe_index(INDEX_NAME)
    if desc.dimension != INDEX_DIMENSIONS:
        raise ValueError(
            f"Index {INDEX_NAME} has {desc.dimension} dimensions, "
            f"but this embedding model requires {INDEX_DIMENSIONS}. "
            "To avoid deleting existing data, recreate the index manually "
            "only after confirming it contains no data you need."
        )
    print(f"Index {INDEX_NAME} already exists.")

if INDEX_NAME not in list_of_indexes:
    print(f"Creating index {INDEX_NAME} with {INDEX_DIMENSIONS} dimensions.")
    pc.create_index(
        INDEX_NAME,
        dimension=INDEX_DIMENSIONS,
        metric="cosine",
        spec=ServerlessSpec(cloud="aws", region="us-east-1"),
    )
print(pc.Index(INDEX_NAME))
index_client = pc.Index(INDEX_NAME)
vector_store = PineconeVectorStore(index_name=INDEX_NAME, embedding=embeddings)


def delete_file_vectors(filename: str) -> None:
    namespaces = index_client.describe_index_stats().namespaces or {}
    if "" not in namespaces:
        print(f"No existing default-namespace vectors to remove for {filename}.")
        return
    index_client.delete(
        namespace="",
        filter={"source_file": {"$eq": filename}},
    )


# 4. Robust polymorphic PARSER
def parse_and_chunk_document(file_path:Path)-> list[Document]:
    """
    Parses and chunks a document based on its file extension.
    Supports PDF, Markdown, and CSV files.
    """
    extension = file_path.suffix.lower()
    raw_chunks: list[Document] = []
    text_splitter = RecursiveCharacterTextSplitter(chunk_size=600, chunk_overlap=60)

    if extension == ".md":
        header_to_split_on = [("##", "Header_1"), ("###", "Header_2"), ("####", "Header_3"), ("#####", "Header_4"), ("######", "Header_5")]
        markdown_splitter = MarkdownHeaderTextSplitter(headers_to_split_on=header_to_split_on)
        header_docs = markdown_splitter.split_text(file_path.read_text())
        raw_chunks = text_splitter.split_documents(header_docs)

    elif extension == ".txt":
        raw_text = file_path.read_text()
        raw_docs = [Document(page_content=raw_text)]
        raw_chunks = text_splitter.split_documents(raw_docs)

    elif extension == ".pdf":
        pdf_docs =[]
        try:
            with open (file_path, "rb") as f:
                pdf_reader = pypdf.PdfReader(f)
                for page_num,page in enumerate(pdf_reader.pages):
                    page_text = page.extract_text()
                    if page_text:
                        pdf_docs.append(Document(page_content=page_text, metadata={"source": str(file_path), "page_number": page_num + 1}))
            raw_chunks = text_splitter.split_documents(pdf_docs)
        except Exception as e:
            print(f"Error reading {file_path}: {e}")
            return []

    elif extension in [".csv", ".tsv"]:
        try:
            df = (
                pd.read_csv(file_path)
                if extension == ".csv"
                else pd.read_csv(file_path, sep="\t")
            )
        except Exception as e:
            print(f"Error reading {file_path}: {e}")
            return []
            
        for index, row in df.iterrows():
            row_dict = row.to_dict()
            row_items = [
                f"{str(col)}: {str(value)}" for col, value in row_dict.items()
                if pd.notna(value) and str(value).strip() != ""
            ]

            if row_items:
                row_text = " | ".join(row_items)
                doc_item = Document(page_content=row_text, metadata={"row_index": int(index)}) 
                raw_chunks.append(doc_item)

   # final sanity check to remove empty chunks and strip whitespace
    valid_chunks = []

    for chunk in raw_chunks:
        clean_text = chunk.page_content.strip()
        if(clean_text):
            chunk.page_content = clean_text
            valid_chunks.append(chunk)
    return valid_chunks




 # 5 incremental Pipleine wih batching and hashing


policy_directory = project_root / "data" / "policy"
target_extensions = {".md", ".pdf", ".csv", ".tsv", ".txt"}
current_files = {}
for file_path in policy_directory.iterdir():
    if file_path.is_file() and file_path.suffix.lower() in target_extensions:
        current_files[file_path.name] = file_path

print(f"Found {len(current_files)} files in policy directory.{policy_directory}")
if not current_files:
    raise RuntimeError(
        f"No supported files found in {policy_directory}. "
        "Add an .md, .pdf, .csv, .tsv, or .txt file before ingestion."
    )


updated_cache = {}
cache_modified = False

cached_filenames = set(hash_cache.keys())
current_filenames = set(current_files.keys())
deleted_files = cached_filenames - current_filenames

for deleted_file in deleted_files:
    print(f"File {deleted_file} has been removed from the policy directory. Removing from cache.")
    delete_file_vectors(deleted_file)
    cache_modified = True

for filename, file_path in current_files.items():
    file_bytes = file_path.read_bytes()
    file_hash = hashlib.md5(file_bytes).hexdigest()

    if hash_cache.get(filename) == file_hash:
        updated_cache[filename] = file_hash
        continue

    print(f"Processing file: {filename}, Hash: {file_hash}")
    chunks = parse_and_chunk_document(file_path)
    if not chunks:
        print(f"No valid chunks found for {filename}. Skipping ingestion.")
        continue

    for chunk in chunks:
        chunk.metadata["source_file"] = filename
        chunk.metadata["file_format"] = file_path.suffix.lstrip(".")
        chunk.metadata["document_type"] = "Compliance Asset"

    delete_file_vectors(filename)
    batch_size = 100
    total_chunks = len(chunks)
    document_ids = [
        f"file:{filename}_chunk:{chunk_index}"
        for chunk_index in range(total_chunks)
    ]
    print(f"Ingesting {total_chunks} chunks for {filename} in batches of {batch_size}...")

    for batch_start in range(0, total_chunks, batch_size):
        batch_docs = chunks[batch_start:batch_start + batch_size]
        batch_ids = document_ids[batch_start:batch_start + batch_size]
        vector_store.add_documents(documents=batch_docs, ids=batch_ids)
        batch_number = batch_start // batch_size + 1
        batch_count = (total_chunks + batch_size - 1) // batch_size
        print(f"Added batch {batch_number} of {batch_count} for {filename}.")

    updated_cache[filename] = file_hash
    cache_modified = True


#6 Sync hash cache to disk if modified

if cache_modified:
    try:
        with open(HASH_CACHE_FILE, "w") as f:
            json.dump(updated_cache, f, indent=4)
        print(f"Hash cache updated and saved to {HASH_CACHE_FILE}.")
    except Exception as e:
        print(f"Error saving hash cache: {e}")
else:
    print("No changes detected in files. Hash cache remains unchanged. Index is up to date.")