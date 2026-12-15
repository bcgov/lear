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

"""Tests to assure the Review Model.

Test-Suite to ensure that the Review Model is working as expected.
"""
import copy

from registry_schemas.example_data import (
    CONTINUATION_IN,
)

from business_model.models import Business, Filing, Review, ReviewStatus
from tests.models import factory_business, factory_filing


def _create_review(filing: Filing, status=ReviewStatus.AWAITING_REVIEW) -> Review:
    review = Review()
    review.filing_id = filing.id
    review.status = status
    review.save()
    return review


def _continuation_in_filing(nr_number='NR 1234567') -> Filing:
    filing_dict = {
        'filing': {
            'header': {
                'name': 'continuationIn',
                'date': '2019-04-08',
                'certifiedBy': 'full name',
                'email': 'no_one@never.get',
            }
        }
    }
    filing_dict['filing']['continuationIn'] = copy.deepcopy(CONTINUATION_IN)
    filing_dict['filing']['continuationIn']['nameRequest']['nrNumber'] = nr_number
    return factory_filing(None, filing_dict)


def _agm_extension_filing(business: Business) -> Filing:
    filing_dict = {
        'filing': {
            'header': {
                'name': 'agmExtension',
                'date': '2019-04-08',
                'certifiedBy': 'full name',
                'email': 'no_one@never.get',
            },
            'business': {'identifier': business.identifier, 'legalType': business.legal_type},
            'agmExtension': {'year': '2024', 'isFirstAgm': True, 'extReqForAgmYear': False}
        }
    }
    return factory_filing(business, filing_dict)


def test_review_save(session):
    """Assert that the review was saved."""
    filing_dict = {
        'filing': {
            'header': {
                'name': 'continuationIn',
                'date': '2019-04-08',
                'certifiedBy': 'full name',
                'email': 'no_one@never.get',
            }
        }
    }
    filing_dict['filing']['continuationIn'] = copy.deepcopy(CONTINUATION_IN)
    filing = factory_filing(None, filing_dict)

    review = Review()
    review.filing_id = filing.id
    review.nr_number = filing_dict['filing']['continuationIn']['nameRequest']['nrNumber']
    review.identifier = filing_dict['filing']['continuationIn']['foreignJurisdiction']['identifier']
    review.contact_email = 'no_one@never.get'
    review.status = ReviewStatus.AWAITING_REVIEW
    review.save()

    assert review.id

    review = Review.find_by_id(review.id)
    assert review

    review = Review.get_review(review.filing_id)
    assert review


def test_review_json_temp_reg_filing(session):
    """Assert the json carries the filing type and the temp registration identifier."""
    filing = _continuation_in_filing()
    filing.temp_reg = None
    filing.save()
    review = _create_review(filing)

    json = review.json
    assert json['filingType'] == 'continuationIn'
    assert json['businessIdentifier'] is None
    assert json['legalName'] is None


def test_review_json_business_filing(session):
    """Assert the json carries the business identifier and legal name for a business-backed filing."""
    business = factory_business('BC1234567', entity_type=Business.LegalTypes.COMP.value)
    filing = _agm_extension_filing(business)
    review = _create_review(filing)

    json = review.json
    assert json['filingType'] == 'agmExtension'
    assert json['businessIdentifier'] == 'BC1234567'
    assert json['legalName'] == business.legal_name


def test_review_meta(session):
    """Assert that data can be kept in the meta property and is only in the json when set."""
    business = factory_business('BC1234571', entity_type=Business.LegalTypes.COMP.value)
    meta = {
        'eligibility': {'eligible': False, 'reasons': ['REQUEST_PERIOD_EXPIRED']},
        'goodStanding': True
    }
    review = Review()
    review.filing_id = _agm_extension_filing(business).id
    review.status = ReviewStatus.AWAITING_REVIEW
    review.meta = meta
    review.save()
    review_without_meta = _create_review(_continuation_in_filing())

    assert Review.find_by_id(review.id).meta == meta
    assert review.json['meta'] == meta
    assert review_without_meta.meta is None
    assert 'meta' not in review_without_meta.json


def test_get_paginated_reviews_filter_by_filing_type(session):
    """Assert reviews can be filtered by the filing type of the reviewed filing."""
    business = factory_business('BC1234568', entity_type=Business.LegalTypes.COMP.value)
    cont_in_review = _create_review(_continuation_in_filing())
    agm_review = _create_review(_agm_extension_filing(business))

    def _ids(filing_types):
        review_filter = Review.ReviewFilter(status=[], filing_types=filing_types)
        result = Review.get_paginated_reviews(review_filter, '')
        return {review['id'] for review in result['reviews']}

    assert _ids([]) >= {cont_in_review.id, agm_review.id}
    assert _ids(['continuationIn']) >= {cont_in_review.id}
    assert agm_review.id not in _ids(['continuationIn'])
    assert _ids(['agmExtension']) == {agm_review.id}
    assert _ids(['agmExtension', 'continuationIn']) >= {cont_in_review.id, agm_review.id}


def test_get_paginated_reviews_filter_by_legal_name(session):
    """Assert reviews can be filtered by the legal name of the business the reviewed filing belongs to."""
    business = factory_business('BC1234569', entity_type=Business.LegalTypes.COMP.value)
    other_business = factory_business('BC1234570', entity_type=Business.LegalTypes.COMP.value)
    cont_in_review = _create_review(_continuation_in_filing())
    agm_review = _create_review(_agm_extension_filing(business))
    other_agm_review = _create_review(_agm_extension_filing(other_business))

    def _ids(legal_name, filing_types=None):
        review_filter = Review.ReviewFilter(status=[], filing_types=filing_types or [], legal_name=legal_name)
        result = Review.get_paginated_reviews(review_filter, '')
        return {review['id'] for review in result['reviews']}

    # no legal name: nothing is left out, including the review whose filing has no business yet
    assert _ids('') >= {cont_in_review.id, agm_review.id, other_agm_review.id}
    # part of the name, in any case
    assert _ids(business.legal_name) == {agm_review.id}
    assert _ids('NAME-BC1234569') == {agm_review.id}
    assert _ids('legal_name-bc12345') >= {agm_review.id, other_agm_review.id}
    assert cont_in_review.id not in _ids('legal_name')
    assert _ids('no business has this name') == set()
    # together with the filing type filter
    assert _ids('bc1234570', ['agmExtension']) == {other_agm_review.id}
    assert _ids('bc1234570', ['continuationIn']) == set()
