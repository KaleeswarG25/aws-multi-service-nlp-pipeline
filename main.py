import time
import json
import boto3
from botocore.exceptions import ClientError

# ==============================================================================
# CONFIGURATION PARAMETERS
# ==============================================================================
AWS_REGION = "us-east-1"
S3_BUCKET_NAME = "YOUR_S3_BUCKET_NAME"               # Replace with your S3 bucket
INPUT_DOCUMENT_KEY = "documents/sample-doc.pdf"       # S3 key of target PDF/image
OUTPUT_JSON_KEY = "outputs/pipeline_results.json"    # S3 key for output analysis
OUTPUT_AUDIO_KEY = "outputs/translated_speech.mp3"    # S3 key for output audio

TARGET_LANGUAGE_CODE = "es"  # 'es' = Spanish, 'fr' = French, 'de' = German
POLLY_VOICE_ID = "Lupe"      # Neural voice matching target language (e.g., Lupe, Lea, Vicki)

# Initialize AWS SDK Clients
s3_client = boto3.client("s3", region_name=AWS_REGION)
textract_client = boto3.client("textract", region_name=AWS_REGION)
comprehend_client = boto3.client("comprehend", region_name=AWS_REGION)
translate_client = boto3.client("translate", region_name=AWS_REGION)
polly_client = boto3.client("polly", region_name=AWS_REGION)


# ==============================================================================
# STEP 1: TEXT EXTRACTION VIA AMAZON TEXTRACT
# ==============================================================================
def extract_text_from_document(bucket: str, document_key: str) -> str:
    """Extracts text from a document stored in S3 using Amazon Textract."""
    print(f"[1/4] Starting Textract asynchronous document analysis for: s3://{bucket}/{document_key}")
    
    response = textract_client.start_document_text_detection(
        DocumentLocation={"S3Object": {"Bucket": bucket, "Name": document_key}}
    )
    job_id = response["JobId"]
    
    # Poll for completion
    while True:
        status_resp = textract_client.get_document_text_detection(JobId=job_id)
        status = status_resp["JobStatus"]
        if status in ["SUCCEEDED", "FAILED"]:
            break
        print("      Extracting text... (waiting 5 seconds)")
        time.sleep(5)

    if status == "FAILED":
        raise RuntimeError(f"Textract job failed: {status_resp.get('StatusMessage')}")

    # Parse output lines
    extracted_lines = []
    for page in [status_resp]:  # Extensible for multi-page pagination
        for item in page["Blocks"]:
            if item["BlockType"] == "LINE":
                extracted_lines.append(item["Text"])

    full_text = " ".join(extracted_lines)
    print(f"      Text extraction complete ({len(full_text)} characters extracted).")
    return full_text


# ==============================================================================
# STEP 2: NLP ANALYSIS VIA AMAZON COMPREHEND
# ==============================================================================
def analyze_text(text: str) -> dict:
    """Analyzes text for sentiment and key entities using Amazon Comprehend."""
    print("[2/4] Running Amazon Comprehend text analysis...")

    # Truncate text if exceeding single-request byte limits (5,000 bytes)
    sample_text = text[:4500]

    # Detect dominant language
    lang_resp = comprehend_client.detect_dominant_language(Text=sample_text)
    primary_lang = lang_resp["Languages"][0]["LanguageCode"]

    # Detect sentiment
    sentiment_resp = comprehend_client.detect_sentiment(
        Text=sample_text, LanguageCode=primary_lang
    )

    # Detect entities
    entities_resp = comprehend_client.detect_entities(
        Text=sample_text, LanguageCode=primary_lang
    )

    results = {
        "detected_language": primary_lang,
        "sentiment": sentiment_resp["Sentiment"],
        "sentiment_scores": sentiment_resp["SentimentScore"],
        "entities": [
            {"Text": e["Text"], "Type": e["Type"], "Score": round(e["Score"], 4)}
            for e in entities_resp["Entities"]
        ]
    }
    print(f"      Primary Language: {primary_lang.upper()} | Sentiment: {results['sentiment']}")
    return results


# ==============================================================================
# STEP 3: TRANSLATION VIA AMAZON TRANSLATE
# ==============================================================================
def translate_text(text: str, source_lang: str, target_lang: str) -> str:
    """Translates text from source language to target language using Amazon Translate."""
    print(f"[3/4] Translating document text from '{source_lang}' to '{target_lang}'...")
    
    # Amazon Translate supports chunks up to 10,000 bytes
    input_text = text[:9500]
    
    response = translate_client.translate_text(
        Text=input_text,
        SourceLanguageCode=source_lang,
        TargetLanguageCode=target_lang
    )
    
    translated_text = response["TranslatedText"]
    print("      Translation successfully completed.")
    return translated_text


# ==============================================================================
# STEP 4: SPEECH SYNTHESIS VIA AMAZON POLLY
# ==============================================================================
def synthesize_speech(text: str, voice_id: str, target_bucket: str, audio_key: str) -> None:
    """Synthesizes text into audio (MP3) using Amazon Polly and saves to S3."""
    print(f"[4/4] Synthesizing audio via Amazon Polly (Voice: {voice_id})...")

    # Limit text payload size for standard synthesize_speech call (3000 chars)
    payload_text = text[:2900]

    response = polly_client.synthesize_speech(
        OutputFormat="mp3",
        Text=payload_text,
        VoiceId=voice_id,
        Engine="neural"
    )

    if "AudioStream" in response:
        # Save directly to S3 bucket
        s3_client.put_object(
            Bucket=target_bucket,
            Key=audio_key,
            Body=response["AudioStream"].read(),
            ContentType="audio/mpeg"
        )
        print(f"      Audio stream saved to s3://{target_bucket}/{audio_key}")
    else:
        raise RuntimeError("Polly failed to return audio stream.")


# ==============================================================================
# MAIN PIPELINE EXECUTION
# ==============================================================================
def main():
    try:
        # 1. Textract Text Extraction
        extracted_text = extract_text_from_document(S3_BUCKET_NAME, INPUT_DOCUMENT_KEY)
        if not extracted_text.strip():
            print("No text detected in document. Exiting pipeline.")
            return

        # 2. Comprehend NLP Processing
        nlp_analysis = analyze_text(extracted_text)

        # 3. Translate Text
        source_lang = nlp_analysis["detected_language"]
        translated_text = translate_text(
            extracted_text, 
            source_lang=source_lang, 
            target_lang=TARGET_LANGUAGE_CODE
        )

        # 4. Polly Speech Generation
        synthesize_speech(
            translated_text, 
            voice_id=POLLY_VOICE_ID, 
            target_bucket=S3_BUCKET_NAME, 
            audio_key=OUTPUT_AUDIO_KEY
        )

        # 5. Save Analysis Manifest to S3
        final_payload = {
            "source_document": INPUT_DOCUMENT_KEY,
            "extracted_text_preview": extracted_text[:500],
            "nlp_analysis": nlp_analysis,
            "translated_text_preview": translated_text[:500],
            "output_audio_location": f"s3://{S3_BUCKET_NAME}/{OUTPUT_AUDIO_KEY}"
        }

        s3_client.put_object(
            Bucket=S3_BUCKET_NAME,
            Key=OUTPUT_JSON_KEY,
            Body=json.dumps(final_payload, indent=2),
            ContentType="application/json"
        )
        
        print("\n=======================================================")
        print("PIPELINE EXECUTION COMPLETE")
        print(f"Analysis Output: s3://{S3_BUCKET_NAME}/{OUTPUT_JSON_KEY}")
        print(f"Audio Output:    s3://{S3_BUCKET_NAME}/{OUTPUT_AUDIO_KEY}")
        print("=======================================================")

    except ClientError as e:
        print(f"\nAWS Client Error: {e.response['Error']['Message']}")
    except Exception as e:
        print(f"\nExecution failed: {str(e)}")


if __name__ == "__main__":
    main()