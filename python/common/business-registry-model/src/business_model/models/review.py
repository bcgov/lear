# Copyright © 2024 Province of British Columbia
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""This module holds the data about review."""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from enum import auto

from sqlalchemy import and_, func, not_
from sqlalchemy.dialects.postgresql import JSONB

from business_model.utils.base import BaseEnum
from business_model.utils.datetime import datetime
from business_model.utils.legislation_datetime import LegislationDatetime

from .db import db


class ReviewStatus(BaseEnum):
    """Render an Enum of the review status."""

    AWAITING_REVIEW = auto()
    CHANGE_REQUESTED = auto()
    RESUBMITTED = auto()
    APPROVED = auto()
    REJECTED = auto()


class Review(db.Model):  # pylint: disable=too-many-instance-attributes
    """This class manages the review."""

    __tablename__ = 'reviews'

    id = db.Column(db.Integer, primary_key=True)
    nr_number = db.Column('nr_number', db.String(15))
    identifier = db.Column('identifier', db.String(50))
    contact_email = db.Column('contact_email', db.String(150))
    status = db.Column('status', db.Enum(ReviewStatus), nullable=False)
    submission_date = db.Column('submission_date',
                                db.DateTime(timezone=True),
                                default=func.now())  # last submission date
    creation_date = db.Column('creation_date', db.DateTime(timezone=True), default=func.now())
    # arbitrary data related to the review (eg: AGM Extension eligibility when the request was submitted)
    meta = db.Column('meta', JSONB, nullable=True)

    # parent keys
    filing_id = db.Column('filing_id', db.Integer, db.ForeignKey('filings.id'), nullable=False)

    # relationships
    review_results = db.relationship('ReviewResult', lazy='dynamic')
    filing = db.relationship('Filing', back_populates='review')

    def save(self):
        """Save the object to the database immediately."""
        db.session.add(self)
        db.session.commit()

    @classmethod
    def find_by_id(cls, review_id) -> Review:
        """Return review by the id."""
        review = None
        if review_id:
            review = cls.query.filter_by(id=review_id).one_or_none()
        return review

    @classmethod
    def get_review(cls, filing_id) -> Review:
        """Return review by the filing id."""
        review = None
        if filing_id:
            review = (db.session.query(Review).
                      filter(Review.filing_id == filing_id).
                      one_or_none())
        return review

    @classmethod
    def get_paginated_reviews(cls, review_filter, mapped_sort_by_column):
        """Return filtered, sorted and paginated reviews."""
        query = db.session.query(Review)

        if review_filter.start_date:
            start_date = datetime.combine(LegislationDatetime.as_utc_timezone_from_legislation_date_str
                                          (review_filter.start_date), datetime.min.time())
            query = query.filter(Review.submission_date >= start_date)
        if review_filter.end_date:
            end_date = datetime.combine(LegislationDatetime.as_utc_timezone_from_legislation_date_str
                                        (review_filter.end_date), datetime.max.time())
            query = query.filter(Review.submission_date <= end_date)
        if review_filter.nr_number:
            query = query.filter(Review.nr_number.ilike(f'%{review_filter.nr_number}%'))
        if review_filter.identifier:
            query = query.filter(Review.identifier.ilike(f'%{review_filter.identifier}%'))
        if review_filter.contact_email:
            query = query.filter(Review.contact_email.ilike(f'%{review_filter.contact_email}%'))
        if review_filter.status:
            query = query.filter(Review.status.in_(review_filter.status))
        query = cls._filter_by_filing(query, review_filter)
        if review_filter.submitted_sort_by:
            column = Review.__table__.columns[mapped_sort_by_column]
            query = query.order_by(column.desc() if review_filter.submitted_sort_order == 'true' else column.asc())
        else:
            query = query.order_by(Review.creation_date.asc())

        pagination = query.paginate(per_page=review_filter.limit, page=review_filter.page)
        results = pagination.items
        total_count = pagination.total

        reviews_list = [
            review.json for review in results
        ]

        reviews = {
            'reviews': reviews_list,
            'page': review_filter.page,
            'limit': review_filter.limit,
            'total': total_count
        }
        return reviews

    @staticmethod
    def _filter_by_filing(query, review_filter):
        """Return the query with the filters that go through the reviewed filing applied.

        A review whose filing still waits on its payment is left out: an AGM Extension request has its review
        from the submit, but staff only decide on it once the pay queue has moved the filing from PENDING to
        AWAITING_REVIEW.
        """
        # pylint: disable=import-outside-toplevel; avoid circular import
        from .business import Business
        from .filing import Filing

        # every filter goes through the filing, so it is joined once
        query = query.join(Review.filing)
        query = query.filter(not_(and_(Review.status == ReviewStatus.AWAITING_REVIEW,
                                       Filing._status == Filing.Status.PENDING.value)))  # pylint: disable=protected-access
        if review_filter.filing_types:
            query = query.filter(
                Filing._filing_type.in_(review_filter.filing_types))  # pylint: disable=protected-access
        if review_filter.legal_name:
            query = (query.join(Business, Filing.business_id == Business.id).
                     filter(Business.legal_name.ilike(f'%{review_filter.legal_name}%')))
        return query

    @property
    def json(self) -> dict:
        """Return Review as a JSON object."""
        business = self._business
        if business:
            business_identifier = business.identifier
        else:
            business_identifier = self.filing.temp_reg if self.filing else None
        review = {
            'id': self.id,
            'nrNumber': self.nr_number,
            'identifier': self.identifier,
            'contactEmail': self.contact_email,
            'status': self.status.name,
            'submissionDate': self.submission_date.isoformat(),
            'creationDate': self.creation_date.isoformat(),
            'filingId': self.filing_id,
            'filingType': self.filing.filing_type if self.filing else None,
            'businessIdentifier': business_identifier,
            'legalName': business.legal_name if business else None,
            'results': [result.json for result in self.review_results]
        }
        if self.meta:
            review['meta'] = copy.deepcopy(self.meta)
        return review

    @property
    def _business(self):
        """Return the business the reviewed filing belongs to, None for a temp registration filing."""
        if not self.filing or not self.filing.business_id:
            return None
        # pylint: disable=import-outside-toplevel; avoid circular import
        from .business import Business
        return Business.find_by_internal_id(self.filing.business_id)

    @dataclass
    class ReviewFilter:
        """Used for filtering and sorting reviews."""

        status: list[str] = field()
        filing_types: list[str] = field(default_factory=list)
        start_date: str = ''
        end_date: str = ''
        nr_number: str = ''
        identifier: str = ''
        contact_email: str = ''
        legal_name: str = ''
        submitted_sort_by: str = ''
        submitted_sort_order: bool = ''
        page: int = 1
        limit: int = 10
