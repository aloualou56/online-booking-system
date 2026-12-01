from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.conf import settings
import stripe
import json
import logging

logger = logging.getLogger(__name__)

from bookings.models import Booking
from .models import Payment
from .utils import create_checkout_session
from django.db import transaction


@login_required
def create_checkout(request, booking_id):
    """Create Stripe Checkout Session and redirect."""
    booking = get_object_or_404(Booking, id=booking_id, customer=request.user)

    if booking.deposit_amount <= 0:
        messages.info(request, 'Δεν απαιτείται προκαταβολή.')
        return redirect('public_booking:booking_success',
                        business_slug=booking.business.slug,
                        booking_id=booking.id)

    success_url = request.build_absolute_uri(
        f'/payments/success/{booking.id}/'
    )
    cancel_url = request.build_absolute_uri(
        f'/payments/cancel/{booking.id}/'
    )

    try:
        session = create_checkout_session(booking, success_url, cancel_url)
        return redirect(session.url, code=303)
    except Exception:
        logger.exception('Stripe checkout creation failed for booking %s', booking.id)
        messages.error(request, 'Σφάλμα κατά τη δημιουργία της πληρωμής. Δοκιμάστε ξανά.')
        return redirect('public_booking:booking_page',
                        business_slug=booking.business.slug)


@login_required
def payment_success(request, booking_id):
    """Handle successful payment return from Stripe."""
    booking = get_object_or_404(Booking, id=booking_id, customer=request.user)

    # The return URL can be opened by anyone, so never trust it on its own:
    # ask Stripe whether the checkout session was actually paid.
    newly_paid = _mark_booking_paid_if_stripe_confirms(booking)
    booking.refresh_from_db()

    if booking.payment_status != 'paid':
        messages.info(request, 'Η πληρωμή σας επεξεργάζεται. Θα λάβετε επιβεβαίωση μόλις ολοκληρωθεί.')
        return redirect('public_booking:booking_success',
                        business_slug=booking.business.slug,
                        booking_id=booking.id)

    # Send confirmation only once, when the payment was just confirmed here.
    if newly_paid and booking.status == 'confirmed':
        should_send_sms = booking.customer_contact_preference in ['phone', 'both']
        should_send_email = booking.customer_contact_preference in ['email', 'both']

        if should_send_sms:
            from notifications.utils import send_booking_confirmation_sms
            send_booking_confirmation_sms(booking)
        if should_send_email:
            from notifications.utils import send_customer_booking_confirmation_email
            send_customer_booking_confirmation_email(booking)

    messages.success(request, 'Η πληρωμή ολοκληρώθηκε επιτυχώς!')
    return redirect('public_booking:booking_success',
                    business_slug=booking.business.slug,
                    booking_id=booking.id)


def _mark_booking_paid_if_stripe_confirms(booking):
    """Check the booking's latest Checkout Session with Stripe. Returns True if it was just marked paid."""
    payment = (
        Payment.objects.filter(booking=booking)
        .exclude(stripe_checkout_session_id='')
        .order_by('-created_at')
        .first()
    )
    if payment is None:
        return False
    try:
        session = stripe.checkout.Session.retrieve(payment.stripe_checkout_session_id)
    except stripe.error.StripeError:
        logger.exception('Could not verify Stripe session for booking %s', booking.id)
        return False
    if session.get('payment_status') != 'paid':
        return False
    return _apply_paid_session(payment, session)


def _apply_paid_session(payment, session):
    """Idempotently mark a payment and its booking as paid. Returns True on first transition."""
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        booking = Booking.objects.select_for_update().get(pk=payment.booking_id)
        if booking.payment_status == 'paid' and payment.status == 'succeeded':
            return False
        payment.stripe_payment_intent_id = session.get('payment_intent') or ''
        payment.status = 'succeeded'
        payment.save()
        booking.payment_status = 'paid'
        booking.save(update_fields=['payment_status', 'updated_at'])
        return True


@login_required
def payment_cancel(request, booking_id):
    """Handle cancelled payment from Stripe."""
    booking = get_object_or_404(Booking, id=booking_id, customer=request.user)
    messages.warning(request, 'Η πληρωμή ακυρώθηκε. Μπορείτε να δοκιμάσετε ξανά.')
    return redirect('public_booking:booking_page',
                    business_slug=booking.business.slug)


@csrf_exempt
def stripe_webhook(request):
    """Handle Stripe webhooks for payment events."""
    payload = request.body
    sig_header = request.META.get('HTTP_STRIPE_SIGNATURE', '')

    try:
        event = stripe.Webhook.construct_event(
            payload, sig_header, settings.STRIPE_WEBHOOK_SECRET
        )
    except (ValueError, stripe.error.SignatureVerificationError):
        return HttpResponse(status=400)

    # Handle checkout.session.completed
    if event['type'] == 'checkout.session.completed':
        session = event['data']['object']
        booking_id = session.get('metadata', {}).get('booking_id')

        if booking_id and session.get('payment_status') == 'paid':
            try:
                payment = Payment.objects.get(
                    stripe_checkout_session_id=session['id']
                )
            except Payment.DoesNotExist:
                logger.warning('Stripe webhook for unknown checkout session %s', session.get('id'))
            else:
                if str(payment.booking_id) == str(booking_id):
                    _apply_paid_session(payment, session)
                else:
                    logger.warning('Stripe session %s metadata does not match booking', session.get('id'))

    return HttpResponse(status=200)
