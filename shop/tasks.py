from celery import shared_task
from django.core.mail import send_mail
from django.conf import settings
from .models import Order


@shared_task
def add_numbers(a, b):
    return a + b



@shared_task
def send_order_notification(order_id):
    order = Order.objects.get(id=order_id)

    subject = f"Новый заказ №{order.id}"

    message = (
        f"Поступил новый заказ!\n"
        f"Покупатель: {order.customer_name}\n"
        f"Телефон: {order.phone}\n"
        f"Сумма: {order.total_price} сом"
    )

    send_mail(
        subject,
        message,
        settings.DEFAULT_FROM_EMAIL,
        ["admin@example.com"],
    )

@shared_task
def send_customer_confirmation(order_id):
    order = Order.objects.get(id=order_id)
    if not order.email:
        return "Email покупателя не указан"

    subject = f"Ваш заказ №{order.id} — AROMA OASIS"

    message = (
        f"Здравствуйте, {order.customer_name}!\n\n"
        f"Спасибо за заказ в AROMA OASIS.\n"
        f"Номер заказа: №{order.id}\n"
        f"Сумма заказа: {order.total_price} сом\n\n"
        f"Мы свяжемся с вами для подтверждения заказа.\n"
        f"Спасибо за покупку!"
    )

    send_mail(
        subject,
        message,
        settings.DEFAULT_FROM_EMAIL,
        [order.email],
    )