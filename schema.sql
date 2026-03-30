--
-- PostgreSQL database dump
--

\restrict lwK4XjRkYeyPblaSfKZMs2dqAhOSbgcJRZlJB4K08RtbpX4Y3sm3gtxGeFOY6KN

-- Dumped from database version 17.6
-- Dumped by pg_dump version 17.6

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET transaction_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: pg_trgm; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;


--
-- Name: EXTENSION pg_trgm; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION pg_trgm IS 'text similarity measurement and index searching based on trigrams';


--
-- Name: pgcrypto; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA public;


--
-- Name: EXTENSION pgcrypto; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION pgcrypto IS 'cryptographic functions';


--
-- Name: mention_category; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.mention_category AS ENUM (
    'reference',
    'topic',
    'fact'
);


--
-- Name: update_total_term_count(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.update_total_term_count() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
  UPDATE documents
    SET total_term_count = (
      SELECT COALESCE(SUM(frequency),0) FROM document_terms WHERE document_id = NEW.document_id
    )
  WHERE id = NEW.document_id;
  RETURN NEW;
END;
$$;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: access_logs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.access_logs (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    user_id uuid,
    action text,
    query_text text,
    result_doc_ids uuid[],
    ip_address text,
    user_agent text,
    created_at timestamp with time zone DEFAULT now()
);


--
-- Name: document_terms; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.document_terms (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    document_id uuid NOT NULL,
    term text NOT NULL,
    lemma text,
    category public.mention_category NOT NULL,
    frequency integer DEFAULT 1 NOT NULL,
    contexts jsonb,
    created_at timestamp with time zone DEFAULT now()
);


--
-- Name: documents; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.documents (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    title text NOT NULL,
    source_url text,
    storage_path text,
    checksum text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    author text,
    language text,
    content_text text,
    content_file_id uuid,
    pages_count integer,
    total_term_count integer DEFAULT 0,
    raw_metadata jsonb,
    processing_status text DEFAULT 'pending'::text
);


--
-- Name: files; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.files (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    document_id uuid NOT NULL,
    kind text NOT NULL,
    page_number integer,
    filename text NOT NULL,
    storage_path text NOT NULL,
    mime_type text,
    size_bytes bigint,
    created_at timestamp with time zone DEFAULT now()
);


--
-- Name: pages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.pages (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    document_id uuid NOT NULL,
    page_number integer NOT NULL,
    text text,
    ocr_confidence numeric,
    width_px integer,
    height_px integer,
    created_at timestamp with time zone DEFAULT now()
);


--
-- Name: users; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.users (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    name text NOT NULL,
    email text,
    role text,
    created_at timestamp with time zone DEFAULT now()
);


--
-- Name: access_logs access_logs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.access_logs
    ADD CONSTRAINT access_logs_pkey PRIMARY KEY (id);


--
-- Name: document_terms document_terms_document_id_term_category_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_terms
    ADD CONSTRAINT document_terms_document_id_term_category_key UNIQUE (document_id, term, category);


--
-- Name: document_terms document_terms_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_terms
    ADD CONSTRAINT document_terms_pkey PRIMARY KEY (id);


--
-- Name: documents documents_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.documents
    ADD CONSTRAINT documents_pkey PRIMARY KEY (id);


--
-- Name: files files_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.files
    ADD CONSTRAINT files_pkey PRIMARY KEY (id);


--
-- Name: pages pages_document_id_page_number_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.pages
    ADD CONSTRAINT pages_document_id_page_number_key UNIQUE (document_id, page_number);


--
-- Name: pages pages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.pages
    ADD CONSTRAINT pages_pkey PRIMARY KEY (id);


--
-- Name: documents uq_documents_checksum; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.documents
    ADD CONSTRAINT uq_documents_checksum UNIQUE (checksum);


--
-- Name: users users_email_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_email_key UNIQUE (email);


--
-- Name: users users_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);


--
-- Name: idx_document_terms_doc_cat; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_document_terms_doc_cat ON public.document_terms USING btree (document_id, category, frequency DESC);


--
-- Name: idx_document_terms_term_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_document_terms_term_trgm ON public.document_terms USING gin (term public.gin_trgm_ops);


--
-- Name: idx_documents_title; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_documents_title ON public.documents USING gin (to_tsvector('russian'::regconfig, COALESCE(title, ''::text)));


--
-- Name: idx_files_doc_kind; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_files_doc_kind ON public.files USING btree (document_id, kind);


--
-- Name: document_terms trg_update_term_count_after_insert; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_update_term_count_after_insert AFTER INSERT OR DELETE OR UPDATE ON public.document_terms FOR EACH ROW EXECUTE FUNCTION public.update_total_term_count();


--
-- Name: access_logs access_logs_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.access_logs
    ADD CONSTRAINT access_logs_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE SET NULL;


--
-- Name: document_terms document_terms_document_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_terms
    ADD CONSTRAINT document_terms_document_id_fkey FOREIGN KEY (document_id) REFERENCES public.documents(id) ON DELETE CASCADE;


--
-- Name: files files_document_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.files
    ADD CONSTRAINT files_document_id_fkey FOREIGN KEY (document_id) REFERENCES public.documents(id) ON DELETE CASCADE;


--
-- Name: pages pages_document_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.pages
    ADD CONSTRAINT pages_document_id_fkey FOREIGN KEY (document_id) REFERENCES public.documents(id) ON DELETE CASCADE;


--
-- PostgreSQL database dump complete
--

\unrestrict lwK4XjRkYeyPblaSfKZMs2dqAhOSbgcJRZlJB4K08RtbpX4Y3sm3gtxGeFOY6KN

